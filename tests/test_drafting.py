import json
from pathlib import Path

import pytest

from job_hunter.config import Config
from job_hunter.db import Database
from job_hunter.drafting import (
    Drafter, NeedsCheck, approve, assemble, check, contact_line, create_drafts, parse_file, pick_variant, reject,
)
from job_hunter.llm import LLMError
from job_hunter.models import Candidate, EmailDraft, JobAnalysis, JobPosting, Match

RESUME = (Path(__file__).parent / "fixtures" / "sample_resume.md").read_text(encoding="utf-8")


def good_draft(**overrides) -> EmailDraft:
    base = dict(
        matches=[
            Match(need="Strong SQL", resume_quote="Wrote the SQL pipelines in BigQuery"),
            Match(need="Experimentation", resume_quote="ran over 120 A/B tests"),
        ],
        subject="Data Scientist role at Ramp",
        opening="I'm a data scientist at Northwind Payments, writing about the Data Scientist role on your team.",
        fit="You need someone to drive experimentation: I designed the framework 6 product teams use and ran over "
            "120 A/B tests. I also own the dbt and Snowflake models behind our revenue dashboards.",
    )
    return EmailDraft(**{**base, **overrides})


def config(tmp_path, **sender) -> Config:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "resume.md").write_text(RESUME, encoding="utf-8")
    return Config.model_validate({
        "database": str(tmp_path / "jobs.db"),
        "resume_path": str(tmp_path / "resume.md"),
        "sender": {"name": "Jordan Avery", "phone": "555 0100", "calendar_url": "https://cal.example/jordan",
                   "process_url": "https://github.com/example/job-hunter", **sender},
    })


# ---- text the code adds -----------------------------------------------------------


def test_layouts_differ_only_in_paragraph_order(tmp_path):
    cfg = config(tmp_path)
    late = assemble(good_draft(), "Drew", "disclosure_late", cfg.sender, cfg.outreach).split("\n\n")
    early = assemble(good_draft(), "Drew", "disclosure_early", cfg.sender, cfg.outreach).split("\n\n")
    assert late[0] == early[0] == "Hi Drew,"
    assert late[-1] == early[-1] == "Jordan Avery"
    assert sorted(late) == sorted(early)  # same paragraphs
    assert late[3].startswith("A note on how this reached you") and early[2] == late[3]
    assert late[3].endswith("The code is at https://github.com/example/job-hunter")
    assert late[4] == ("I would much rather talk than automate. You can pick a time at "
                       "https://cal.example/jordan or call me on 555 0100.")
    assert late[5] == "If this is not relevant to you, say so and I will not write again."


def test_contact_line_uses_what_is_filled_in(tmp_path):
    assert contact_line(config(tmp_path, calendar_url="").sender) == "You can reach me on 555 0100."
    assert contact_line(config(tmp_path, phone="").sender) == "You can pick a time at https://cal.example/jordan"
    assert contact_line(config(tmp_path, phone="", calendar_url="").sender) == "Just reply to this email."


def test_a_greeting_or_line_breaks_from_the_model_are_tidied(tmp_path):
    cfg = config(tmp_path)
    draft = good_draft(opening='"Hi Drew, I am writing about\nthe Data Scientist role."')
    body = assemble(draft, "Drew", "disclosure_late", cfg.sender, cfg.outreach)
    assert body.split("\n\n")[1] == "I am writing about the Data Scientist role."


# ---- checks -----------------------------------------------------------------------


def run_check(draft: EmailDraft, max_words: int = 220) -> list[str]:
    return check(draft, "word " * 100, RESUME, "Data Scientist Ramp minimum of 4 years", max_words)


def test_a_grounded_draft_has_nothing_to_check():
    assert run_check(good_draft()) == []


def test_evidence_is_matched_despite_markdown_case_and_punctuation():
    draft = good_draft(matches=[Match(need="dbt", resume_quote="own the DBT and Snowflake models — behind the company's")])
    assert run_check(draft) == []


def test_invented_experience_is_flagged():
    draft = good_draft(matches=[Match(need="Payments", resume_quote="Led the fraud detection team at Stripe")])
    [warning] = run_check(draft)
    assert warning.startswith('Evidence not found in your resume: "Led the fraud detection team at Stripe"')
    assert run_check(good_draft(matches=[]))[0].startswith("The model gave no evidence")
    assert "too short to check" in run_check(good_draft(matches=[Match(need="SQL", resume_quote="SQL")]))[0]


def test_numbers_must_come_from_the_resume_or_the_posting():
    assert run_check(good_draft(fit="I have 4 years of experience and ran over 120 A/B tests.")) == []  # 4 is in the posting
    warnings = run_check(good_draft(fit="I cut churn by 35% and ran over 1,200 A/B tests."))
    assert warnings == [
        "The number 1200 appears in the email but not in your resume or the posting.",
        "The number 35 appears in the email but not in your resume or the posting.",
    ]


def test_stock_wording_and_resume_style_openings_are_flagged():
    draft = good_draft(
        subject="Data Scientist Role at Ramp - Leading Analytics and Innovation",
        opening="Experienced Data Scientist with 4 years in industry.",
        fit="I am passionate about leveraging data and ran over 120 A/B tests!",
    )
    assert run_check(draft) == [
        'Stock wording to rewrite: "leverag", "passionate", "innovation", "!".',
        "The opening does not start in the first person; it may read like a resume headline.",
        "The subject line is over 8 words.",
    ]


def test_placeholders_length_and_subject_are_flagged():
    assert "placeholder" in run_check(good_draft(opening="I am [Your Name], writing about the role."))[0]
    assert "limit is 50" in run_check(good_draft(), max_words=50)[0]
    assert "subject line" in run_check(good_draft(subject="x" * 90))[0]


# ---- the experiment's assignment ----------------------------------------------------


def test_pick_variant_keeps_groups_even():
    variants = ["disclosure_late", "disclosure_early"]
    assert pick_variant({"disclosure_late": 3, "disclosure_early": 2}, variants, "a@x.com") == "disclosure_early"
    assert pick_variant({"disclosure_late": 1}, variants, "a@x.com") == "disclosure_early"
    # Ties are a coin flip that depends only on the seed, so a rerun gives the same answer.
    picks = {pick_variant({}, variants, f"person{i}@x.com") for i in range(40)}
    assert picks == set(variants)
    assert pick_variant({}, variants, "a@x.com") == pick_variant({}, variants, "a@x.com")


# ---- drafting and approval, end to end ----------------------------------------------


class StubBackend:
    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.calls = answer or good_draft(), error, []

    def ask(self, model, system, user, schema, temperature=0.0):
        self.calls.append({"model": model, "system": system, "user": user, "schema": schema, "temperature": temperature})
        if self.error:
            raise self.error
        return self.answer


def seed(db: Database, company: str, people: list[tuple]) -> int:
    job_id, _ = db.upsert_job(JobPosting(source="test", source_id=company, company=company, title="Data Scientist",
                                         location="New York, NY", description="x"))
    db.save_analysis(job_id, "parse-model", JobAnalysis(
        summary="Analytics role.", responsibilities=["Drive experimentation"], must_haves=["Strong SQL"],
        nice_to_haves=["dbt"], seniority="mid", team="Growth Data", reports_to="",
        hiring_manager_titles=["Director of Data Science"], recruiter_titles=["Technical Recruiter"],
        named_contacts=[],
    ), 82)
    for name, role, email, status, blocked in people:
        db.save_contact(job_id, Candidate(name=name, title=role.replace("_", " ").title(), email=email, email_status=status),
                        role, 90, "test", "hunter", do_not_contact=blocked)
    return job_id


def make(tmp_path, backend=None):
    cfg = config(tmp_path)
    db = Database(cfg.database)
    backend = backend or StubBackend()
    drafter = Drafter(backend, "writer-model", cfg.sender, cfg.outreach)
    return cfg, db, backend, drafter


def test_create_drafts_writes_files_and_skips_who_it_should(tmp_path):
    cfg, db, backend, drafter = make(tmp_path)
    seed(db, "Ramp", [
        ("Drew Pinta", "hiring_manager", "drew@ramp.com", "valid", False),
        ("Aaron White", "recruiter", "aaron@ramp.com", "valid", False),
        ("Una Verified", "recruiter", "una@ramp.com", "unknown", False),  # address not confirmed
        ("Opted Out", "recruiter", "opted@ramp.com", "valid", True),  # asked not to be contacted
        ("No Address", "hiring_manager", "", "", False),
    ])
    seed(db, "Ramp Labs", [("Aaron White", "recruiter", "Aaron@ramp.com", "valid", False)])  # same person, second job
    seed(db, "Acme", [("Dana Lee", "hiring_manager", "dana@acme.com", "valid", False)])

    report = create_drafts(db, cfg, drafter, log=lambda _: None)
    assert (report.created, report.failed, report.with_warnings) == (3, 0, 0)
    emails = {e["contact_name"]: e for e in db.emails()}
    assert set(emails) == {"Drew Pinta", "Aaron White", "Dana Lee"}  # Aaron gets one email, not two
    assert all(e["status"] == "draft" and e["model"] == "writer-model" for e in emails.values())
    # The two hiring managers are split across the two versions.
    assert {emails["Drew Pinta"]["variant"], emails["Dana Lee"]["variant"]} == {"disclosure_late", "disclosure_early"}

    drew = emails["Drew Pinta"]
    text = Path(drew["file_path"]).read_text(encoding="utf-8")
    assert text.startswith(f"# Draft {drew['id']}: Drew Pinta at Ramp (Data Scientist)\n# To: drew@ramp.com")
    assert '#   - Strong SQL  <-  "Wrote the SQL pipelines in BigQuery"' in text
    assert parse_file(text) == (drew["subject"], drew["body"])
    assert drew["body"].startswith("Hi Drew,\n\n") and drew["body"].endswith("\n\nJordan Avery")

    # What the model was told, and what it was not.
    call = next(c for c in backend.calls if "Drew Pinta" in c["user"])
    assert "Recipient: Drew Pinta, Hiring Manager (likely the hiring manager for this role)" in call["user"]
    assert "What the posting requires:\n- Strong SQL" in call["user"]
    assert "<resume>" in call["system"] and call["temperature"] == 0.6
    assert "555 0100" not in call["system"] + call["user"]  # contact details never go to the model

    # A second run has nothing left to do.
    assert create_drafts(db, cfg, drafter, log=lambda _: None).created == 0


def second_job(db: Database, company: str, title: str, people: list[tuple]) -> int:
    job_id, _ = db.upsert_job(JobPosting(source="test", source_id=f"{company}-2", company=company, title=title,
                                         location="Remote", description="y", url=f"https://jobs.example.com/{company}/2"))
    db.save_analysis(job_id, "parse-model", JobAnalysis(
        summary="Ops role.", responsibilities=[], must_haves=["Automation"], nice_to_haves=[], seniority="staff",
        team="Data", reports_to="", hiring_manager_titles=[], recruiter_titles=[], named_contacts=[]), 70)
    for name, role, email, status, blocked in people:
        db.save_contact(job_id, Candidate(name=name, title=role, email=email, email_status=status),
                        role, 90, "test", "hunter", do_not_contact=blocked)
    return job_id


def test_a_person_found_for_two_jobs_gets_one_email_naming_both(tmp_path):
    cfg, db, backend, drafter = make(tmp_path)
    seed(db, "Ramp", [("Drew Pinta", "hiring_manager", "drew@ramp.com", "valid", False),
                      ("Aaron White", "recruiter", "aaron@ramp.com", "valid", False)])
    create_drafts(db, cfg, drafter, log=lambda _: None)
    aaron = next(e for e in db.emails() if e["contact_name"] == "Aaron White")
    path = Path(aaron["file_path"])
    path.write_text(path.read_text(encoding="utf-8").replace("Hi Aaron,", "Hi Aaron, (edited)"), encoding="utf-8")

    ops = second_job(db, "Ramp", "AI Operations Lead", [
        ("Aaron White", "recruiter", "Aaron@ramp.com", "valid", False),   # the same recruiter
        ("Kim Ops", "hiring_manager", "kim@ramp.com", "valid", False)])   # the new role's own manager
    report = create_drafts(db, cfg, drafter, log=lambda _: None)
    assert report.created == 1  # Kim only: Aaron is not written to twice
    emails = {e["contact_name"]: e for e in db.emails()}
    assert len([e for e in db.emails() if e["contact_name"] == "Aaron White"]) == 1
    assert emails["Kim Ops"]["job_id"] == ops
    aaron = db.email(aaron["id"])
    assert json.loads(aaron["also_jobs"]) == [ops]
    line = "I have also applied for your AI Operations Lead (https://jobs.example.com/Ramp/2) opening."
    text = path.read_text(encoding="utf-8")
    assert "Hi Aaron, (edited)" in text and line in text  # the edit is kept and the line added
    assert line in aaron["body"] and "also names the AI Operations Lead role" in aaron["warnings"]
    assert parse_file(text)[1].index(line) < parse_file(text)[1].index("Jordan Avery")
    assert "Drew Pinta" not in report.notes[0] and "now names both" in report.notes[0]
    # Nothing new on a second run, and the line is not added twice.
    again = create_drafts(db, cfg, drafter, log=lambda _: None)
    assert again.created == 0 and not again.notes
    assert path.read_text(encoding="utf-8").count(line) == 1


def test_an_email_already_sent_is_left_alone(tmp_path):
    cfg, db, _, drafter = make(tmp_path)
    seed(db, "Ramp", [("Aaron White", "recruiter", "aaron@ramp.com", "valid", False)])
    create_drafts(db, cfg, drafter, log=lambda _: None)
    email = db.emails()[0]
    approve(db, email["id"])
    body = db.email(email["id"])["body"]
    second_job(db, "Ramp", "AI Operations Lead", [("Aaron White", "recruiter", "aaron@ramp.com", "valid", False)])
    report = create_drafts(db, cfg, drafter, log=lambda _: None)
    assert report.created == 0 and "is approved and does not name AI Operations Lead" in report.notes[0]
    assert db.email(email["id"])["body"] == body and db.email(email["id"])["also_jobs"] == "[]"
    db.conn.execute("UPDATE emails SET status = 'sent', sent_at = '2026-12-01T10:00:00+00:00' WHERE id = ?",
                    (email["id"],))
    db.conn.commit()
    report = create_drafts(db, cfg, drafter, log=lambda _: None)
    assert "already emailed on 2026-12-01" in report.notes[0] and "no second cold email" in report.notes[0]


def test_a_redraft_keeps_the_other_role(tmp_path):
    from job_hunter.drafting import redraft
    cfg, db, backend, drafter = make(tmp_path)
    seed(db, "Ramp", [("Aaron White", "recruiter", "aaron@ramp.com", "valid", False)])
    create_drafts(db, cfg, drafter, log=lambda _: None)
    ops = second_job(db, "Ramp", "AI Operations Lead", [("Aaron White", "recruiter", "aaron@ramp.com", "valid", False)])
    create_drafts(db, cfg, drafter, log=lambda _: None)
    email = db.emails()[0]
    redraft(db, cfg, drafter, email["id"], log=lambda _: None)
    assert "I have also applied for your AI Operations Lead" in db.email(email["id"])["body"]
    assert "do not mention them yourself" in backend.calls[-1]["user"] and ops


def test_unconfirmed_addresses_are_drafted_only_when_allowed_and_carry_a_warning(tmp_path):
    cfg, db, _, drafter = make(tmp_path)
    seed(db, "Ramp", [("Stella Guess", "hiring_manager", "stella@ramp.com", "accept_all", False)])
    assert create_drafts(db, cfg, drafter, log=lambda _: None).created == 0  # off by default
    cfg.contacts.allow_accept_all = True
    report = create_drafts(db, cfg, drafter, log=lambda _: None)
    assert (report.created, report.with_warnings) == (1, 1)
    [email] = db.emails()
    assert "stella@ramp.com is a guess Hunter could not confirm" in email["warnings"]
    assert "CHECK BEFORE APPROVING" in Path(email["file_path"]).read_text(encoding="utf-8")
    with pytest.raises(NeedsCheck):
        approve(db, email["id"])


BRIEF = """---
contact_id: {cid}
name: Drew Pinta
company: Ramp
identity: confirmed
researched: 2026-12-14
---
## Who they are
- Director of Growth Data Science at Ramp [S1]

## What they have made or said in public
- Gave a talk on experimentation at a 2026 data conference [S2]

## Common ground
- Both teach statistics to non-specialists [S2]

## Communication style
- Short, plain posts [S1]

## Openers
1. Your talk on running experiments with small samples [S2]
2. Ramp's new procurement product [S3]

## Uncertain or left out
- Nothing personal was collected.

## Sources
[S1] https://www.linkedin.com/in/drew-pinta
[S2] https://example.org/talks/experiments
[S3] https://ramp.com/blog/procurement
"""


def test_a_passing_lead_brief_goes_to_the_model_and_its_sources_into_the_file(tmp_path):
    pytest.importorskip("job_hunter.leads")
    cfg, db, backend, drafter = make(tmp_path)
    job_id = seed(db, "Ramp", [("Drew Pinta", "hiring_manager", "drew@ramp.com", "valid", False)])
    db.set_company_domain(job_id, "ramp.com")
    [contact] = db.contacts(job_id)
    leads_dir = tmp_path / "leads"
    leads_dir.mkdir()
    (leads_dir / f"{contact['id']}-drew-pinta.md").write_text(BRIEF.format(cid=contact["id"]), encoding="utf-8")

    assert create_drafts(db, cfg, drafter, log=lambda _: None).created == 1
    [call] = backend.calls
    assert "<lead_brief>" in call["user"] and "Your talk on running experiments" in call["user"]
    text = Path(db.emails()[0]["file_path"]).read_text(encoding="utf-8")
    assert "# Sources:\n#   - Company website: https://ramp.com" in text
    assert "#   - [S3] https://ramp.com/blog/procurement" in text


def test_a_failing_lead_brief_is_left_out_with_a_warning_but_the_website_is_still_listed(tmp_path):
    pytest.importorskip("job_hunter.leads")
    cfg, db, backend, drafter = make(tmp_path)
    job_id = seed(db, "Ramp", [("Drew Pinta", "hiring_manager", "drew@ramp.com", "valid", False)])
    db.set_company_domain(job_id, "ramp.com")
    [contact] = db.contacts(job_id)
    (tmp_path / "leads").mkdir()
    (tmp_path / "leads" / f"{contact['id']}-drew-pinta.md").write_text("no front matter", encoding="utf-8")

    create_drafts(db, cfg, drafter, log=lambda _: None)
    assert "<lead_brief>" not in backend.calls[0]["user"]
    [email] = db.emails()
    assert "was not used" in email["warnings"]
    assert "Company website: https://ramp.com" in Path(email["file_path"]).read_text(encoding="utf-8")


def test_approval_takes_the_edited_file(tmp_path):
    cfg, db, _, drafter = make(tmp_path)
    seed(db, "Ramp", [("Drew Pinta", "hiring_manager", "drew@ramp.com", "valid", False)])
    create_drafts(db, cfg, drafter, log=lambda _: None)
    [email] = db.emails()
    path = Path(email["file_path"])
    path.write_text(path.read_text(encoding="utf-8").replace("Subject: Data Scientist role at Ramp",
                                                             "Subject: Growth data role") + "\nP.S. Edited by hand.\n",
                    encoding="utf-8")
    subject, body = approve(db, email["id"])
    saved = db.email(email["id"])
    assert (saved["status"], saved["subject"]) == ("approved", "Growth data role") and subject == "Growth data role"
    assert saved["body"].endswith("P.S. Edited by hand.") and saved["sent_at"] is None
    with pytest.raises(ValueError, match="already approved"):
        approve(db, email["id"])


def test_a_draft_with_warnings_needs_a_deliberate_approval(tmp_path):
    invented = good_draft(matches=[Match(need="Payments", resume_quote="Led the fraud detection team at Stripe")])
    cfg, db, _, drafter = make(tmp_path, StubBackend(invented))
    seed(db, "Ramp", [("Drew Pinta", "hiring_manager", "drew@ramp.com", "valid", False)])
    report = create_drafts(db, cfg, drafter, log=lambda _: None)
    assert report.with_warnings == 1
    [email] = db.emails()
    assert "# CHECK BEFORE APPROVING:" in Path(email["file_path"]).read_text(encoding="utf-8")
    assert json.loads(email["warnings"])[0].startswith("Evidence not found in your resume")
    with pytest.raises(NeedsCheck) as info:
        approve(db, email["id"])
    assert len(info.value.warnings) == 1 and db.email(email["id"])["status"] == "draft"
    approve(db, email["id"], checked=True)
    assert db.email(email["id"])["status"] == "approved"


def test_reject_and_broken_files(tmp_path):
    cfg, db, _, drafter = make(tmp_path)
    seed(db, "Ramp", [("Drew Pinta", "hiring_manager", "drew@ramp.com", "valid", False),
                      ("Aaron White", "recruiter", "aaron@ramp.com", "valid", False)])
    create_drafts(db, cfg, drafter, log=lambda _: None)
    first, second = db.emails()
    reject(db, first["id"])
    assert db.email(first["id"])["status"] == "rejected"
    assert create_drafts(db, cfg, drafter, log=lambda _: None).created == 0  # a rejected contact is not redrafted
    Path(second["file_path"]).write_text("# notes only\n\nno subject line here\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Subject:"):
        approve(db, second["id"])
    with pytest.raises(ValueError, match="no draft"):
        approve(db, 999)


def test_model_failures_are_reported_and_a_dead_server_stops_the_run(tmp_path):
    people = [("Drew Pinta", "hiring_manager", "drew@ramp.com", "valid", False),
              ("Aaron White", "recruiter", "aaron@ramp.com", "valid", False)]
    cfg, db, backend, drafter = make(tmp_path, StubBackend(error=LLMError("bad answer")))
    seed(db, "Ramp", people)
    report = create_drafts(db, cfg, drafter, log=lambda _: None)
    assert (report.created, report.failed, len(backend.calls)) == (0, 2, 2)

    cfg, db, backend, drafter = make(tmp_path / "second", StubBackend(error=LLMError("server down", fatal=True)))
    seed(db, "Ramp", people)
    report = create_drafts(db, cfg, drafter, log=lambda _: None)
    assert (report.failed, len(backend.calls)) == (1, 1)  # stopped after the first
