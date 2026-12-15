"""Several resume versions: one is chosen per job by its title and used for scoring and drafting."""

import sqlite3

from job_hunter.analyze import analyze_jobs
from job_hunter.config import Config
from job_hunter.db import Database
from job_hunter.drafting import Drafter, create_drafts
from job_hunter.llm import Analyst
from job_hunter.models import (
    Candidate, EmailDraft, FitJudgements, JobAnalysis, JobPosting, Judgement, Match, PostingFacts,
)

ARCHITECT = "# Sam Example\n\nAI Architect\n\n- Wrote the program's roadmap: 84 tracked requirements from discovery through approval.\n"
ENGINEER = "# Sam Example\n\nAI Engineer\n\n- Built a retrieval-augmented generation system that answers questions with exact citations.\n"


def config(tmp_path) -> Config:
    (tmp_path / "architect.md").write_text(ARCHITECT, encoding="utf-8")
    (tmp_path / "engineer.md").write_text(ENGINEER, encoding="utf-8")
    return Config.model_validate({
        "database": str(tmp_path / "jobs.db"),
        "sender": {"name": "Sam Example"},
        "resumes": [
            {"name": "architect", "path": str(tmp_path / "architect.md"), "title": "AI Architect",
             "match_titles": ["architect", "principal", "staff", "head", "lead"]},
            {"name": "engineer", "path": str(tmp_path / "engineer.md"), "title": "AI Engineer"},
        ],
    })


def analysis() -> JobAnalysis:
    return JobAnalysis(
        summary="Builds AI systems.", responsibilities=["Build RAG systems"],
        must_haves=["Retrieval-augmented generation"], nice_to_haves=["Roadmap ownership"],
        seniority="senior", team="AI", reports_to="", hiring_manager_titles=["Director of AI"],
        recruiter_titles=["Technical Recruiter"], named_contacts=[],
    )


# What a model would say for either resume: each claim quotes one of them, so only the claim
# that quotes the resume actually being checked survives.
JUDGED = FitJudgements(judgements=[
    Judgement(number=1, requirement="Retrieval-augmented generation", verdict="met",
              evidence="Built a retrieval-augmented generation system"),
    Judgement(number=2, requirement="Roadmap ownership", verdict="met", evidence="Wrote the program's roadmap"),
])


def test_pick_resume_by_job_title(tmp_path):
    cfg = config(tmp_path)
    pick = lambda title: cfg.pick_resume(title).name
    assert pick("AI Solutions Architect") == "architect"
    assert pick("Principal Applied AI Engineer") == "architect"
    assert pick("Head of AI") == "architect"
    assert pick("Senior AI Engineer") == "engineer"  # the default for everything else
    assert pick("Leadership Recruiter") == "engineer"  # whole words only: "lead" is not in "leadership"
    assert cfg.resume_named("architect").title == "AI Architect" and cfg.resume_named("gone") is None


def test_single_resume_setups_still_work(tmp_path):
    (tmp_path / "cv.md").write_text("One resume.", encoding="utf-8")
    cfg = Config.model_validate({"resume_path": str(tmp_path / "cv.md")})
    profile = cfg.pick_resume("Anything at all")
    assert (profile.name, profile.read(), profile.title) == ("default", "One resume.", "")


class RecordingBackend:
    """Answers with the canned answer for the schema asked for (or the only one it was given)."""

    def __init__(self, *answers):
        self.answers, self.calls = answers, []

    def ask(self, model, system, user, schema, temperature=0.0):
        self.calls.append({"system": system, "user": user, "schema": schema})
        return next((a for a in self.answers if isinstance(a, schema)), self.answers[0])


def reader() -> RecordingBackend:
    return RecordingBackend(PostingFacts(**analysis().model_dump(exclude={"checks"})), JUDGED)


def add_job(db: Database, title: str) -> int:
    job_id, _ = db.upsert_job(JobPosting(source="test", source_id=title, company="Acme", title=title,
                                         location="Remote", description="We need someone to build RAG systems."))
    return job_id


def test_each_job_is_scored_against_the_resume_its_title_selects(tmp_path):
    cfg, db = config(tmp_path), Database(str(tmp_path / "jobs.db"))
    architect_job, engineer_job = add_job(db, "AI Architect"), add_job(db, "AI Engineer")
    backend = reader()
    lines = []
    done, failed = analyze_jobs(db, Analyst(backend, "parse-model"), cfg, log=lines.append)
    assert (done, failed) == (2, 0)
    assert db.analysis_resume(architect_job) == "architect" and db.analysis_resume(engineer_job) == "engineer"
    checks = {c["user"].split("\n")[0]: c["system"] for c in backend.calls if c["schema"] is FitJudgements}
    architect, engineer = checks["Role: AI Architect at Acme"], checks["Role: AI Engineer at Acme"]
    assert "84 tracked requirements" in architect and "84 tracked requirements" not in engineer
    assert "exact citations" in engineer
    # The score is counted from what each resume really shows: the engineer resume backs the
    # required item (3 of 4 points), the architect resume only the preferred one (1 of 4).
    rows = {row["title"]: (row["fit_score"], row["resume"]) for row in db.list_jobs()}
    assert rows == {"AI Architect": (25, "architect"), "AI Engineer": (75, "engineer")}
    assert [(c.verdict, c.claimed) for c in db.analysis(architect_job).checks] == [("missing", "met"), ("met", "met")]
    engineer_line = next(line for line in lines if "AI Engineer" in line)
    assert engineer_line.endswith(
        "fit 75 against the engineer resume (1 of 1 required met; 0 of 1 preferred met); "
        "1 claim without a real resume passage thrown out"
    )


def test_rescore_checks_earlier_postings_again_without_rereading_them(tmp_path):
    cfg, db = config(tmp_path), Database(str(tmp_path / "jobs.db"))
    unscored, old_method = add_job(db, "AI Engineer"), add_job(db, "AI Architect")
    skipped = add_job(db, "Staff AI Engineer")
    db.save_analysis(unscored, "old-model", analysis(), None)  # read before any resume existed
    db.save_analysis(old_method, "old-model", analysis(), 88, resume="engineer")  # the model's own number
    db.save_analysis(skipped, "old-model", analysis(), 90, resume="architect")
    db.set_job_status(skipped, "skipped")
    backend = reader()
    analyst = Analyst(backend, "parse-model")
    assert analyze_jobs(db, analyst, cfg, log=lambda _: None) == (0, 0)  # nothing new, nothing touched
    lines = []
    assert analyze_jobs(db, analyst, cfg, log=lines.append, rescore=True) == (2, 0)
    assert all(call["schema"] is FitJudgements for call in backend.calls)  # no posting was read again
    scores = {row["title"]: (row["fit_score"], row["resume"]) for row in db.list_jobs()}
    assert scores == {"AI Engineer": (75, "engineer"), "AI Architect": (25, "architect"),
                      "Staff AI Engineer": (90, "architect")}  # the skipped job is left alone
    assert "was unscored, now fit 75" in lines[0] and "was 88, now fit 25" in lines[1]
    assert db.analysis(old_method).summary == "Builds AI systems."  # the stored facts are kept

    # A limit covers new and rescored postings together, and new ones come first.
    new_job = add_job(db, "Applied AI Engineer")
    assert analyze_jobs(db, analyst, cfg, limit=2, log=lambda _: None, rescore=True) == (2, 0)
    assert db.job(new_job)["status"] == "analyzed"

    # A posting whose resume file is gone keeps the score it had.
    (tmp_path / "engineer.md").unlink()
    assert analyze_jobs(db, analyst, cfg, log=lambda _: None, rescore=True) == (1, 0)
    assert db.analysis_score(unscored) == 75


def test_the_email_is_written_from_the_same_resume_and_title(tmp_path):
    cfg, db = config(tmp_path), Database(str(tmp_path / "jobs.db"))
    architect_job, engineer_job = add_job(db, "AI Architect"), add_job(db, "AI Engineer")
    # The architect job was scored against the architect resume; the other has no record,
    # so the choice falls back to its title.
    db.save_analysis(architect_job, "m", analysis(), 80, resume="architect")
    db.save_analysis(engineer_job, "m", analysis(), 75)
    for job_id, name in ((architect_job, "Ada Hiring"), (engineer_job, "Ben Hiring")):
        db.save_contact(job_id, Candidate(name=name, title="Director of AI", email=f"{name.split()[0].lower()}@acme.com",
                                          email_status="valid"), "hiring_manager", 90, "test", "hunter")
    written = EmailDraft(
        matches=[Match(need="RAG", resume_quote="Built a retrieval-augmented generation system")],
        subject="AI role at Acme", opening="I am writing about the role on your team.",
        fit="I built a retrieval-augmented generation system that answers questions with exact citations.",
    )
    backend = RecordingBackend(written)
    report = create_drafts(db, cfg, Drafter(backend, "writer", cfg.sender, cfg.outreach), log=lambda _: None)
    assert report.created == 2

    emails = {e["contact_name"]: e for e in db.emails()}
    assert (emails["Ada Hiring"]["resume"], emails["Ben Hiring"]["resume"]) == ("architect", "engineer")
    ada_call = next(c for c in backend.calls if "Ada Hiring" in c["user"])
    ben_call = next(c for c in backend.calls if "Ben Hiring" in c["user"])
    assert ada_call["user"].startswith("Sender's title for this role: AI Architect\nRecipient: Ada Hiring")
    assert "84 tracked requirements" in ada_call["system"]
    assert ben_call["user"].startswith("Sender's title for this role: AI Engineer\n")
    assert "84 tracked requirements" not in ben_call["system"]
    # The same quoted evidence is real in one resume and absent from the other, and is checked
    # against whichever resume that email was written from.
    assert emails["Ben Hiring"]["warnings"] == "[]"
    assert "Evidence not found in your resume" in emails["Ada Hiring"]["warnings"]


def test_a_missing_resume_file_skips_the_draft_with_a_note(tmp_path):
    cfg, db = config(tmp_path), Database(str(tmp_path / "jobs.db"))
    job_id = add_job(db, "AI Engineer")
    db.save_analysis(job_id, "m", analysis(), 75, resume="engineer")
    db.save_contact(job_id, Candidate(name="Ben Hiring", email="ben@acme.com", email_status="valid"),
                    "hiring_manager", 90, "test", "hunter")
    (tmp_path / "engineer.md").unlink()
    backend = RecordingBackend(None)
    report = create_drafts(db, cfg, Drafter(backend, "writer", cfg.sender, cfg.outreach), log=lambda _: None)
    assert report.created == 0 and backend.calls == []
    assert "missing or empty" in report.notes[0]


def test_a_database_from_before_resume_profiles_is_upgraded_on_open(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE jobs (id INTEGER PRIMARY KEY, dedupe_key TEXT NOT NULL UNIQUE, company TEXT NOT NULL, "
        "title TEXT NOT NULL, location TEXT NOT NULL DEFAULT '', remote INTEGER, team TEXT NOT NULL DEFAULT '', "
        "url TEXT NOT NULL DEFAULT '', apply_url TEXT NOT NULL DEFAULT '', company_domain TEXT NOT NULL DEFAULT '', "
        "description TEXT NOT NULL DEFAULT '', posted_at TEXT, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, "
        "status TEXT NOT NULL DEFAULT 'new');"
        "CREATE TABLE job_analysis (job_id INTEGER PRIMARY KEY, model TEXT NOT NULL, fit_score INTEGER, "
        "analysis_json TEXT NOT NULL, created_at TEXT NOT NULL);"
        "INSERT INTO jobs (id, dedupe_key, company, title, first_seen_at, last_seen_at, status) "
        "VALUES (1, 'k', 'Acme', 'AI Engineer', 't', 't', 'analyzed');"
    )
    old.execute("INSERT INTO job_analysis VALUES (1, 'm', NULL, ?, 't')", (analysis().model_dump_json(),))
    old.commit()
    old.close()

    db = Database(path)
    assert db.analysis_resume(1) == ""  # the old row is kept, with the new column empty
    assert db.analysis(1).summary == "Builds AI systems."
    db.save_analysis(1, "m", analysis(), 70, resume="engineer")
    assert db.analysis_resume(1) == "engineer"
