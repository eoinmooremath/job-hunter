"""Freshness: the fit score stays as it is, and priority puts new postings ahead of old ones."""

from datetime import datetime, timedelta, timezone

from job_hunter.db import Database
from job_hunter.models import Candidate, JobAnalysis, JobPosting


def analysis() -> JobAnalysis:
    return JobAnalysis(summary="s", responsibilities=[], must_haves=[], nice_to_haves=[], seniority="mid", team="",
                       reports_to="", hiring_manager_titles=[], recruiter_titles=[], named_contacts=[])


def add(db: Database, title: str, fit: int, days_old: float | None) -> int:
    posted = None if days_old is None else datetime.now(timezone.utc) - timedelta(days=days_old)
    job_id, _ = db.upsert_job(JobPosting(source="test", source_id=title, company="Acme", title=title,
                                         description="x", posted_at=posted))
    db.save_analysis(job_id, "m", analysis(), fit)
    return job_id


def test_priority_keeps_fit_and_puts_fresh_leads_first(tmp_path):
    db = Database(str(tmp_path / "jobs.db"))
    add(db, "Old, fits best", 75, days_old=90)  # penalty capped at 20: priority 55
    add(db, "New, fits well", 70, days_old=2)  # within a week: no penalty, priority 70
    add(db, "Two weeks old", 72, days_old=17.2)  # 10 days past the grace week: 5 points off, 67
    add(db, "No date", 60, days_old=None)  # first seen just now: treated as new
    rows = db.list_jobs()
    assert [(r["title"], r["fit_score"], r["priority"]) for r in rows] == [
        ("New, fits well", 70, 70), ("Two weeks old", 72, 67), ("No date", 60, 60), ("Old, fits best", 75, 55),
    ]
    assert [r["age_days"] for r in rows] == [2, 17, 0, 90]
    assert [r["title"] for r in db.jobs_needing_contacts(60)] == ["New, fits well", "Two weeks old", "No date",
                                                                  "Old, fits best"]  # the fit threshold is unchanged
    assert [r["title"] for r in db.job_rows()][0] == "New, fits well"


def test_drafting_order_follows_priority(tmp_path):
    db = Database(str(tmp_path / "jobs.db"))
    old, new = add(db, "Old", 80, days_old=60), add(db, "New", 70, days_old=1)
    for job_id, name in ((old, "Olive Old"), (new, "Nina New")):
        db.save_contact(job_id, Candidate(name=name, email=f"{name.split()[0].lower()}@acme.com", email_status="valid"),
                        "hiring_manager", 90, "test", "hunter")
    assert [c["name"] for c in db.contacts_to_draft(("valid",))] == ["Nina New", "Olive Old"]


def test_dates_with_fractions_and_offsets_are_read(tmp_path):
    db = Database(str(tmp_path / "jobs.db"))
    job_id = add(db, "x", 50, days_old=None)
    db.conn.execute("UPDATE jobs SET posted_at = ? WHERE id = ?", ("2025-12-17T11:20:30.041000-05:00", job_id))
    assert db.list_jobs()[0]["age_days"] > 300
