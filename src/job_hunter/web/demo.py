"""Made-up data for trying the dashboard without touching real data (`job-hunter serve --demo`).

Every person and company here is invented, and every address is at example.com, a domain
reserved for examples. The demo app is built with sending off and no mail server, so it cannot
send anything whatever config.yaml or .env say.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

from ..db import Database
from ..drafting import Draft, render_file
from ..models import Candidate, JobPosting
from ..sending import local_now, to_utc_iso

SENDER = {"name": "Sam Example", "email": "sam.example@example.com"}
RAW_CONFIG = {"sender": SENDER, "outreach": {"sending_enabled": False, "follow_up_days": 4}}

RESUMES = {
    "standard": ("Data Scientist", """# Sam Example
Data scientist · sam.example@example.com · fictional, for the demo only

## Experience

### Senior Data Scientist, Northwind Payments (2021 – present)
- Built and ran the forecasting service used for quarterly planning
- Designed the experimentation framework six product teams use; ran over 120 A/B tests
- Own the dbt and Snowflake models behind the revenue dashboards

### Data Analyst, Brightside Logistics (2018 – 2021)
- Wrote the SQL pipelines in BigQuery that replaced a weekly manual report

## Education
- Ph.D. in Statistics, Example University
- Taught university statistics for fifteen years to mixed audiences

## Skills
Python, SQL, dbt, Snowflake, BigQuery, experiment design
"""),
    "ml_engineer": ("ML Engineer", """# Sam Example
Machine learning engineer · sam.example@example.com · fictional, for the demo only

## Experience

### Senior Data Scientist, Northwind Payments (2021 – present)
- Built and ran the forecasting service used for quarterly planning, from notebook to production
- Designed the experimentation framework six product teams use

## Skills
Python, SQL, model serving, monitoring
"""),
}

BASE_COVER = """# Sam Example
sam.example@example.com

Dear Hiring Team,

I build experimentation and forecasting systems that product teams rely on every week.

At Northwind Payments I designed the experimentation framework six product teams use and ran over 120 A/B tests.

Thank you for your time. I would be glad to talk.

Sincerely,

Sam Example
"""


SKILLS_YAML = """skills:
  - id: forecasting
    name: Forecasting
    level: core
    years: 4
    areas: [data, ai]
    links:
      - quote: Built and ran the forecasting service used for quarterly planning
  - id: experiments
    name: Experimentation
    level: core
    years: 4
    areas: [data]
    links:
      - quote: Designed the experimentation framework six product teams use; ran over 120 A/B tests
  - id: sql
    name: SQL
    level: core
    years: 6
    areas: [data, software]
    links:
      - quote: Wrote the SQL pipelines in BigQuery that replaced a weekly manual report
  - id: teaching
    name: Teaching
    level: expert
    years: 15
    areas: [communication]
    links:
      - quote: Taught university statistics for fifteen years to mixed audiences
"""

BRIEF = """---
contact_id: {contact_id}
name: Dana Lee
company: Northwind Analytics
identity: confirmed
researched: 2026-12-10
---
## Who they are
- Directs data science at Northwind Analytics [S1]

## The company
- Northwind Analytics builds demand forecasts for regional grocery chains [S2]
- It announced a planning product for small stores this year [S3]

## What they have made or said in public
- Spoke about forecast accuracy at a meetup [S1]

## Common ground
- Both work on forecasting for planning [S1]

## Communication style
- Short, concrete posts [S1]

## Openers
1. Her talk on forecast accuracy [S1]
2. The small-store planning product [S3]

## Uncertain or left out
- Nothing personal is used.

## Sources
- [S1] https://example.com/people/dana-lee (Team page)
- [S2] https://northwind.example.com/about (About page)
- [S3] https://example.com/press/northwind-planning (Press release)
"""


def demo_raw_config(folder: Path) -> dict:
    """The demo's config: sending off, and its own made-up resumes and skills list in `folder`."""
    return {**RAW_CONFIG,
            "sender": {**SENDER, "credentials": "Ph.D.", "phone": "555 0100", "city": "Springfield",
                       "github_url": "https://example.com/sam-example"},
            "skills_path": str(folder / "skills.yaml"),
            "resumes": [{"name": name, "path": str(folder / "resumes" / f"{name}.md"), "title": title}
                        for name, (title, _) in RESUMES.items()]}


class DemoWriter:
    """Stands in for the local model in the demo: it builds the five paragraphs from the material in
    the prompt (its first quotes and company line), so the whole flow can be tried without Ollama."""

    def ask(self, model, system, user, schema, temperature=0.0):
        import re

        from ..cover_letters import CoverLetterDraft, Paragraph

        quotes = re.findall(r'^\s*-\s+"(.+)"$', user, flags=re.M)
        facts = re.findall(r"^\[(\w+)\] (.+)$", user, flags=re.M)
        role = re.search(r"^Role: (.+)$", user, flags=re.M).group(1)
        company = re.search(r"^Company: (.+)$", user, flags=re.M).group(1)
        talk = [q for q in quotes if "Taught" in q]
        work = [q for q in quotes if q not in talk] or ["(no resume line)"]
        sid, fact = facts[0] if facts else ("P", f"{company} is hiring for this role")
        lower = lambda s: s[:1].lower() + s[1:]  # noqa: E731
        return CoverLetterDraft(
            opening=f"I am applying for the {role} role at {company}. {fact}, which is the kind of planning work "
                    "my models support.",
            opening_source=sid,
            main_proof=Paragraph(text=f"For your first requirement: I {lower(work[0])}.", resume_quotes=work[:1]),
            second_proof=Paragraph(text=f"I also {lower(work[1 % len(work)])}.", resume_quotes=work[1:2] or work[:1]),
            communication=Paragraph(text=("My Ph.D. and teaching taught me to explain technical work to mixed "
                                          "audiences: I " + lower(talk[0]) + ".") if talk else
                                    "My Ph.D. taught me to explain technical work to mixed audiences.",
                                    resume_quotes=talk[:1]),
            closing="I would bring careful forecasting work to your team, and would welcome a conversation.",
        )


def demo_writer() -> tuple:
    return DemoWriter(), "demo-writer"


class NotConnected:
    """Stands in for Gmail in the demo: every Gmail button says so instead of connecting."""

    def __enter__(self):
        raise ConnectionError("the demo is not connected to Gmail")

    def __exit__(self, *exc):
        return False

JOBS = [
    ("Northwind Analytics", "Senior Data Scientist", "New York, NY", 84),
    ("Contoso Labs", "Machine Learning Engineer", "Remote (US)", 76),
    ("Fabrikam Health", "Applied Scientist", "Boston, MA", 68),
    ("Tailspin Data", "Data Scientist, Growth", "Chicago, IL", 61),
    ("Wingtip Robotics", "Staff ML Engineer", "Austin, TX", 47),
    ("Adatum Retail", "Analytics Engineer", "Seattle, WA", None),
]

# job index, name, title, role
PEOPLE = [
    (0, "Dana Lee", "Director of Data Science", "hiring_manager"),
    (0, "Riley Kim", "Technical Recruiter", "recruiter"),
    (1, "Morgan Diaz", "Head of Machine Learning", "hiring_manager"),
    (1, "Avery Patel", "Senior Recruiter", "recruiter"),
    (2, "Jordan Chen", "Principal Scientist", "hiring_manager"),
    (2, "Casey Brooks", "Talent Partner", "recruiter"),
    (3, "Quinn Foster", "Data Science Manager", "hiring_manager"),
    (3, "Taylor Nguyen", "Recruiting Lead", "recruiter"),
    (4, "Sky Rivera", "ML Engineering Manager", "hiring_manager"),
    (4, "Jamie Ortiz", "Recruiter", "recruiter"),
    (1, "Drew Park", "Staff Engineer", "other"),
    (2, "Robin Shaw", "Recruiting Coordinator", "recruiter"),
]

REASONS = {
    "hiring_manager": "Leads the team this role joins, one level above it.",
    "recruiter": "Recruits for data and machine learning roles at this company.",
    "other": "Same team, but a peer rather than the person hiring.",
}

# person index, what happens to their email, warnings at drafting
PLAN = [
    (0, "draft", ["The number 120 appears in the email but not in your resume or the posting."]),
    (1, "draft", []),
    (2, "draft", ['Stock wording to rewrite: "passionate".']),
    (3, "scheduled", []),
    (4, "sent", []),
    (5, "sent", []),
    (6, "sent", []),
    (7, "failed", []),
    (8, "due", []),
    (9, "opted_out", []),
    (10, "interrupted", []),
    (11, "in_drafts", []),
]

CHECKS = [
    {"requirement": "4+ years building production ML or analytics", "required": True, "verdict": "met",
     "evidence": "Built and ran the forecasting service used for quarterly planning", "claimed": "met",
     "skill": "forecasting"},
    {"requirement": "Strong SQL and Python", "required": True, "verdict": "met",
     "evidence": "Wrote the SQL pipelines in BigQuery", "claimed": "met", "skill": "sql"},
    {"requirement": "Experience with causal inference", "required": True, "verdict": "partly",
     "evidence": "ran over 120 A/B tests", "claimed": "met", "skill": "experiments"},
    {"requirement": "10+ years leading ML teams", "required": True, "verdict": "missing", "claimed": "partly",
     "too_few_years": True, "note": "Asks for at least twice the years your skills list shows."},
    {"requirement": "Kubernetes", "required": False, "verdict": "missing", "claimed": "partly",
     "note": 'The model called this partly, but its quote is not in the resume: "deployed on k8s"'},
    {"requirement": "dbt", "required": False, "verdict": "met", "evidence": "own the dbt and Snowflake models",
     "claimed": "met", "skill": ""},
]

PARAGRAPHS = {
    "opening": "I'm a data scientist who builds experimentation and forecasting systems, and I'm writing about the "
               "{title} role on your team.",
    "fit": "You need someone who can take a model from notebook to production. I designed the experimentation "
           "framework six product teams use and ran over 120 A/B tests, and I own the dbt and Snowflake models "
           "behind our revenue dashboards.",
    "disclosure": "A note on how this reached you: I built a small pipeline that reads job postings and drafts a "
                  "first version of this email. I read, edit and send each one myself.",
    "closing": "I would much rather talk than automate. Just reply to this email.",
    "opt_out": "If this is not relevant to you, say so and I will not write again.",
}


def demo_body(first: str, title: str, variant: str) -> str:
    """The demo email in the paragraph order of its A/B version, as the real drafter builds it."""
    from ..config import LAYOUTS

    parts = [PARAGRAPHS[key].format(title=title) for key in LAYOUTS[variant]]
    return "\n\n".join([f"Hi {first},", *parts, "Sam Example"])


def seed_demo(folder: Path) -> Path:
    """Fill `folder` with a demo database and draft files. Returns the database path."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "resumes").mkdir(exist_ok=True)
    for name, (_, text) in RESUMES.items():
        (folder / "resumes" / f"{name}.md").write_text(text, encoding="utf-8")
    (folder / "skills.yaml").write_text(SKILLS_YAML, encoding="utf-8")
    drafts = folder / "drafts"
    drafts.mkdir(exist_ok=True)
    db_path = folder / "demo.db"
    db = Database(db_path)
    try:
        _seed(db, drafts)
    finally:
        db.close()
    return db_path


DEMO_APPLICANT = {
    "name": "Sam Example", "first_name": "Sam", "last_name": "Example", "email": "sam.example@example.com",
    "phone": "555 0100", "location": {"city": "Springfield", "region": "Oregon", "country": "United States"},
    "current_company": "Northwind Payments", "linkedin_url": "https://example.com/in/sam-example",
    "work_authorization": [{"country": "United States", "authorized": True, "needs_sponsorship": False}],
    "notice_period": "2 weeks", "how_did_you_hear": ["Company website", "Other"],
}


def _demo_form(job_id: int):
    from ..applying.forms import ApplicationForm, FormField, Option

    yes_no = [Option(label="Yes", value="Yes"), Option(label="No", value="No")]
    return ApplicationForm(
        ats="ashby", company_slug="northwind-demo", posting_id=f"demo-{job_id}", title="Senior Data Scientist",
        posting_url="https://example.com/jobs/0", apply_url="https://example.com/jobs/0/application",
        source_url="https://example.com/jobs/0/form.json",
        notes=["A made-up form for the demo, in the shape Ashby returns."],
        fields=[
            FormField(key="_systemfield_name", label="Name", kind="text", required=True, system="name"),
            FormField(key="_systemfield_email", label="Email", kind="email", required=True, system="email"),
            FormField(key="phone", label="Phone", kind="phone", required=True, system="phone"),
            FormField(key="_systemfield_resume", label="Resume", kind="file", required=True, system="resume"),
            FormField(key="linkedin", label="LinkedIn profile", kind="url", system="linkedin"),
            FormField(key="q1", label="Are you legally authorized to work in the United States?", kind="select",
                      required=True, options=yes_no),
            FormField(key="q2", label="Will you now or in the future require visa sponsorship?", kind="select",
                      required=True, options=yes_no),
            FormField(key="q3", label="How did you hear about this role?", kind="select",
                      options=[Option(label=o, value=o) for o in ("Company website", "LinkedIn", "Referral", "Other")]),
            FormField(key="_systemfield_cover_letter", label="Cover letter", kind="file", system="cover_letter"),
            FormField(key="q4", label="What is your salary expectation?", kind="text", required=True),
            FormField(key="eeo_gender", label="Gender", kind="select", section="Voluntary self-identification",
                      voluntary=True, options=[Option(label=o, value=o) for o in ("Man", "Woman", "Decline to self-identify")]),
        ])


def _seed_application(db: Database, job_id: int, folder: Path) -> None:
    """One application packet, filled from the made-up applicant and left for review."""
    from ..applying import packets
    from ..applying.profile import Applicant
    from ..config import Config, ResumeProfile

    config = Config(database=str(db.path), resumes=[
        ResumeProfile(name=name, path=str(folder / "resumes" / f"{name}.md"), title=title)
        for name, (title, _) in RESUMES.items()])
    try:
        packets.build_packet(db, config, Applicant.model_validate(DEMO_APPLICANT), job_id, client=None,
                             form=_demo_form(job_id), log=lambda _: None)
    except Exception:  # the demo should open even if this part breaks
        pass


def _address(name: str) -> str:
    return name.lower().replace(" ", ".") + "@example.com"


def _seed(db: Database, drafts: Path) -> None:
    moment = local_now()
    job_ids = []
    for index, (company, title, location, score) in enumerate(JOBS):
        job_id, _ = db.upsert_job(JobPosting(
            source="demo", source_id=str(index), company=company, title=title, location=location,
            url=f"https://example.com/jobs/{index}", company_domain="example.com",
            description=f"{company} is hiring a {title}.\n\nYou will build models, run experiments and work with "
                        "product teams.\n\nRequired: Python, SQL, 4+ years of experience.\nPreferred: dbt.",
        ))
        job_ids.append(job_id)
        if score is None:
            continue
        analysis = {
            "summary": f"A {title.lower()} role building models and experiments with product teams.",
            "responsibilities": ["Build and ship models", "Design experiments", "Partner with product"],
            "must_haves": [c["requirement"] for c in CHECKS if c["required"]],
            "nice_to_haves": [c["requirement"] for c in CHECKS if not c["required"]],
            "seniority": "senior", "team": "Data", "reports_to": "",
            "hiring_manager_titles": ["Director of Data Science"], "recruiter_titles": ["Technical Recruiter"],
            "named_contacts": [], "checks": CHECKS,
        }
        # Stored as raw JSON, as the analysis step stores it, so the demo does not depend on models.py.
        db.conn.execute(
            "INSERT INTO job_analysis (job_id, model, fit_score, analysis_json, created_at, resume) "
            "VALUES (?, 'demo-model', ?, ?, ?, 'standard')",
            (job_id, score, json.dumps(analysis), to_utc_iso(moment - timedelta(days=8))),
        )
        db.conn.execute("UPDATE jobs SET status = ? WHERE id = ?",
                        ("contacts_found" if score >= 60 else "analyzed", job_id))
    db.conn.commit()

    contact_ids = []
    for job_index, name, title, role in PEOPLE:
        # Profile links point at example.com, so no real person's page is ever linked.
        db.save_contact(job_ids[job_index], Candidate(name=name, title=title, email=_address(name),
                                                      email_status="valid", found_via="web_search",
                                                      linkedin_url="https://example.com/in/" + name.lower().replace(" ", "-")),
                        role, 80, REASONS.get(role, "Title matches the team that is hiring."), "hunter")
        contact_ids.append(db.conn.execute("SELECT id FROM contacts WHERE email = ?", (_address(name),)).fetchone()[0])

    leads = Path(db.path).parent / "leads"
    leads.mkdir(exist_ok=True)
    (leads / f"{contact_ids[0]}-dana-lee.md").write_text(BRIEF.replace("{contact_id}", str(contact_ids[0])),
                                                         encoding="utf-8")
    variants = ["disclosure_late", "disclosure_early"]
    for i, (person, fate, warnings) in enumerate(PLAN):
        job_index, name, _, _ = PEOPLE[person]
        company, job_title = JOBS[job_index][0], JOBS[job_index][1]
        address = _address(name)
        variant = variants[(i // 2) % 2]
        draft = Draft(subject=f"{job_title} role at {company}", body=demo_body(name.split()[0], job_title, variant),
                      variant=variant, warnings=warnings,
                      evidence=[{"need": "Experimentation", "resume_quote": "ran over 120 A/B tests"},
                                {"need": "Strong SQL", "resume_quote": "Wrote the SQL pipelines in BigQuery"}])
        email_id = db.add_email(job_ids[job_index], contact_ids[person], address, draft.variant, "demo-writer",
                                draft.subject, draft.body, json.dumps(draft.warnings), json.dumps(draft.evidence),
                                resume="standard")
        path = drafts / f"{email_id:04d}-demo.md"
        path.write_text(render_file(email_id, name, address, company, job_title, draft, "demo-writer"), encoding="utf-8")
        db.set_email_file(email_id, str(path))
        if fate == "draft":
            continue
        days_ago = max(1, 9 - i) if fate in ("sent", "failed", "interrupted") else 0
        written = to_utc_iso(moment - timedelta(days=days_ago, hours=20))
        db.decide_email(email_id, "approved")
        db.conn.execute("UPDATE emails SET created_at = ?, decided_at = ? WHERE id = ?", (written, written, email_id))
        db.conn.commit()
        if fate == "scheduled":
            db.schedule_email(email_id, to_utc_iso(moment + timedelta(days=1)))
        elif fate == "opted_out":
            # They asked not to be contacted after the email was approved: a send run must skip it.
            db.conn.execute("UPDATE contacts SET do_not_contact = 1 WHERE email = ?", (address,))
            db.conn.commit()
        elif fate == "in_drafts":
            db.mark_in_drafts(email_id, f"<demo-draft-{email_id}@example.com>")
        elif fate in ("sent", "failed", "interrupted"):
            db.claim_for_sending(email_id)
            sent_at = to_utc_iso(moment - timedelta(days=days_ago))
            if fate == "sent":
                db.mark_sent(email_id, f"<demo-{email_id}@example.com>", sent_at)
            elif fate == "failed":
                db.mark_send_failed(email_id, "SMTPRecipientsRefused: 550 No such user")

    sent = db.outreach_log()
    first_sent = next((r for r in reversed(sent) if r["status"] == "sent"), None)
    if first_sent is not None:
        db.add_event(first_sent["id"], "reply", f"from {first_sent['to_email']}: Re: {first_sent['subject']} "
                                                "(matched by thread)", ref="<demo-reply@example.com>")
        db.set_outcome(first_sent["id"], "callback", "call booked for Thursday")
    from .. import documents

    base = documents.create(db, "cover_letter", "Cover letter (base)", BASE_COVER, status="approved")
    specific = documents.create(
        db, "cover_letter", "Cover letter · Northwind Analytics",
        BASE_COVER.replace("Dear Hiring Team,", "Dear Dana,").replace(
            "I build experimentation", "I am writing about the Senior Data Scientist role at Northwind Analytics. I build "
            "experimentation").replace("every week.", "every week, which is the work your team describes."),
        based_on=f"doc:{base}", job_id=job_ids[0], status="approved")
    tailored = documents.create(
        db, "resume", "standard v2 Northwind",
        RESUMES["standard"][1].replace("## Skills", "## Selected results\n- Cut planning error with the forecasting "
                                                     "service used for quarterly planning\n\n## Skills"),
        based_on="profile:standard", job_id=job_ids[0])
    first_draft = db.conn.execute("SELECT id FROM emails WHERE status = 'draft' ORDER BY id LIMIT 1").fetchone()
    if first_draft:
        raw = {"resumes": [{"name": n, "path": str(drafts.parent / "resumes" / f"{n}.md")} for n in RESUMES]}
        documents.choose(db, raw, first_draft["id"], "resume", f"doc:{tailored}")
        documents.choose(db, raw, first_draft["id"], "cover_letter", f"doc:{specific}")
    _seed_application(db, job_ids[0], drafts.parent)
    for service, action, credits in (("serpapi", "search", 1), ("serpapi", "search", 1), ("hunter", "email_finder", 1),
                                     ("hunter", "email_verifier", 0.5), ("model", "draft_email", 0)):
        db.log_usage(service, action, credits)
