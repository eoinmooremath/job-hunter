"""A made-up database for the dashboard and sending tests. Every person is fictional (example.com)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from job_hunter.db import Database
from job_hunter.drafting import Draft, render_file
from job_hunter.models import Candidate, JobPosting

ANALYSIS = {
    "summary": "Builds the data platform.",
    "responsibilities": ["Own the pipelines"],
    "must_haves": ["Strong SQL"],
    "nice_to_haves": ["dbt"],
    "seniority": "senior",
    "team": "Data",
    "reports_to": "",
    "hiring_manager_titles": ["Head of Data"],
    "recruiter_titles": ["Technical Recruiter"],
    "named_contacts": [],
    "checks": [
        {"requirement": "Strong SQL", "required": True, "verdict": "met",
         "evidence": "Wrote the SQL pipelines in BigQuery", "claimed": "met", "note": ""},
        {"requirement": "Kubernetes", "required": True, "verdict": "missing", "evidence": "",
         "claimed": "partly", "note": "the passage the model gave is not in the resume"},
        {"requirement": "dbt", "required": False, "verdict": "partly", "evidence": "own the dbt models"},
    ],
}


def seed_demo(folder: Path) -> dict:
    """Jobs, contacts and emails in every state. Returns ids and paths for the tests."""
    folder.mkdir(parents=True, exist_ok=True)
    db_path = folder / "data" / "demo.db"
    drafts = folder / "data" / "drafts"
    drafts.mkdir(parents=True, exist_ok=True)
    db = Database(db_path)
    ids: dict = {"db_path": str(db_path), "drafts": drafts}

    def job(company: str, title: str, score: int, analysis: dict | None = None) -> int:
        job_id, _ = db.upsert_job(JobPosting(source="test", source_id=f"{company}-{title}", company=company,
                                             title=title, location="Remote, US", description="x",
                                             url=f"https://jobs.example.com/{company.lower()}"))
        db.conn.execute(
            "INSERT INTO job_analysis (job_id, model, fit_score, analysis_json, created_at, resume) "
            "VALUES (?, 'demo-model', ?, ?, '2026-12-01T10:00:00+00:00', 'ai_engineer')",
            (job_id, score, json.dumps(analysis or ANALYSIS)),
        )
        db.conn.execute("UPDATE jobs SET status = 'contacts_found' WHERE id = ?", (job_id,))
        db.conn.commit()
        return job_id

    def person(job_id: int, name: str, role: str, address: str, blocked: bool = False) -> int:
        db.save_contact(job_id, Candidate(name=name, title=role.replace("_", " ").title(), email=address,
                                          email_status="valid"), role, 80, "demo", "hunter", do_not_contact=blocked)
        return db.conn.execute("SELECT id FROM contacts WHERE job_id = ? AND name = ?", (job_id, name)).fetchone()[0]

    def email(job_id: int, contact_id: int, name: str, address: str, variant: str, warnings: list[str],
              company: str) -> int:
        draft = Draft(subject=f"Data role at {company}", body=f"Hi {name.split()[0]},\n\nI build data platforms.\n\nAlex Demo",
                      variant=variant, warnings=warnings,
                      evidence=[{"need": "Strong SQL", "resume_quote": "Wrote the SQL pipelines in BigQuery"}])
        email_id = db.add_email(job_id, contact_id, address, variant, "demo-writer", draft.subject, draft.body,
                                json.dumps(warnings), json.dumps(draft.evidence), resume="ai_engineer")
        path = drafts / f"{email_id:04d}-demo.md"
        path.write_text(render_file(email_id, name, address, company, "Data Engineer", draft, "demo-writer"),
                        encoding="utf-8")
        db.set_email_file(email_id, str(path))
        return email_id

    j1 = job("Examplify", "Data Engineer", 82)
    j2 = job("Samplesoft", "Analytics Engineer", 64, analysis={"summary": "Old shape", "checks": "not a list"})
    j3 = job("Demo Labs", "ML Engineer", 71, analysis={
        "summary": "Newer shape", "checks": [{"text": "Python", "kind": "preferred", "status": "met"}, "Go"]})
    ids["jobs"] = (j1, j2, j3)

    c_clean = person(j1, "Pat Clean", "hiring_manager", "pat@example.com")
    c_warn = person(j1, "Robin Warn", "recruiter", "robin@example.com")
    c_due = person(j2, "Sam Due", "hiring_manager", "sam@example.com")
    c_later = person(j2, "Lee Later", "recruiter", "lee@example.com")
    c_sent = person(j3, "Kim Sent", "hiring_manager", "kim@example.com")
    c_dnc = person(j3, "Dee Blocked", "recruiter", "dee@example.com")

    ids["clean"] = email(j1, c_clean, "Pat Clean", "pat@example.com", "disclosure_late", [], "Examplify")
    ids["warn"] = email(j1, c_warn, "Robin Warn", "robin@example.com", "disclosure_early",
                        ["The number 35 appears in the email but not in your resume or the posting."], "Examplify")
    ids["due"] = email(j2, c_due, "Sam Due", "sam@example.com", "disclosure_early", [], "Samplesoft")
    ids["later"] = email(j2, c_later, "Lee Later", "lee@example.com", "disclosure_late", [], "Samplesoft")
    ids["sent"] = email(j3, c_sent, "Kim Sent", "kim@example.com", "disclosure_late", [], "Demo Labs")
    ids["dnc"] = email(j3, c_dnc, "Dee Blocked", "dee@example.com", "disclosure_early", [], "Demo Labs")

    for key in ("due", "later", "dnc"):
        db.decide_email(ids[key], "approved")
    db.schedule_email(ids["due"], "2026-12-01T09:00:00+00:00")
    db.schedule_email(ids["later"], "2027-01-04T09:00:00+00:00")
    db.decide_email(ids["sent"], "approved")
    db.conn.execute("UPDATE emails SET created_at = '2026-12-05T09:00:00+00:00', "
                    "decided_at = '2026-12-06T09:00:00+00:00' WHERE id = ?", (ids["sent"],))
    db.mark_sent(ids["sent"], "<demo-1@example.com>", "2026-12-07T14:00:00+00:00")
    # Dee asked not to be contacted after her email was approved.
    db.conn.execute("UPDATE contacts SET do_not_contact = 1 WHERE id = ?", (c_dnc,))
    db.conn.commit()

    db.log_usage("hunter", "email_finder", 1, job_id=j1)
    db.log_usage("hunter", "email_verifier", 0.5, job_id=j1)
    db.log_usage("serpapi", "search", 1, job_id=j1)
    db.close()
    return ids


@pytest.fixture
def demo(tmp_path) -> dict:
    return seed_demo(tmp_path)
