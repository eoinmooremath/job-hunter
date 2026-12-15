"""SQLite storage. One file holds postings, analysis, contacts and API spend."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .dedupe import dedupe_key
from .models import Candidate, JobAnalysis, JobPosting

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
    id INTEGER PRIMARY KEY,
    ats TEXT NOT NULL,
    slug TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT 'config',        -- config | discovered | manual
    discovered_from TEXT NOT NULL DEFAULT '',
    last_fetched_at TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (ats, slug)
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    dedupe_key TEXT NOT NULL UNIQUE,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    remote INTEGER,
    team TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    apply_url TEXT NOT NULL DEFAULT '',
    company_domain TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    posted_at TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new'            -- new | analyzed | contacts_found | no_contacts | skipped
);

CREATE TABLE IF NOT EXISTS job_sightings (
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    job_id INTEGER NOT NULL REFERENCES jobs (id),
    url TEXT NOT NULL DEFAULT '',
    seen_at TEXT NOT NULL,
    PRIMARY KEY (source, source_id)
);

CREATE TABLE IF NOT EXISTS job_analysis (
    job_id INTEGER PRIMARY KEY REFERENCES jobs (id),
    model TEXT NOT NULL,
    fit_score INTEGER,
    analysis_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    resume TEXT NOT NULL DEFAULT ''               -- which resume profile it was scored against
);

CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs (id),
    name TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'other',           -- hiring_manager | recruiter | other
    linkedin_url TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    email_status TEXT NOT NULL DEFAULT '',        -- valid | accept_all | unknown | ...
    email_source TEXT NOT NULL DEFAULT '',        -- posting | hunter | rocketreach
    found_via TEXT NOT NULL DEFAULT '',
    rank_score INTEGER,
    rank_reason TEXT NOT NULL DEFAULT '',
    do_not_contact INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE (job_id, name)
);

CREATE TABLE IF NOT EXISTS emails (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs (id),
    contact_id INTEGER NOT NULL UNIQUE REFERENCES contacts (id),
    to_email TEXT NOT NULL,
    variant TEXT NOT NULL,
    model TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    warnings TEXT NOT NULL DEFAULT '[]',          -- JSON list of things to check before approving
    evidence TEXT NOT NULL DEFAULT '[]',          -- JSON list of {need, resume_quote}
    status TEXT NOT NULL DEFAULT 'draft',         -- draft | approved | rejected | sent
    file_path TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    decided_at TEXT,
    sent_at TEXT,
    resume TEXT NOT NULL DEFAULT ''               -- which resume profile the email was written from
);

CREATE TABLE IF NOT EXISTS api_usage (
    id INTEGER PRIMARY KEY,
    service TEXT NOT NULL,
    action TEXT NOT NULL,
    credits REAL NOT NULL DEFAULT 0,
    job_id INTEGER,
    at TEXT NOT NULL
);
"""


# Columns added after the first version. A database made earlier gets them on open.
ADDED_COLUMNS = [
    ("job_analysis", "resume", "TEXT NOT NULL DEFAULT ''"),
    ("emails", "resume", "TEXT NOT NULL DEFAULT ''"),
]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        for table, column, definition in ADDED_COLUMNS:
            existing = {row["name"] for row in self.conn.execute(f"PRAGMA table_info({table})")}
            if column not in existing:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ---- companies (the job-board watch list) ---------------------------------

    def add_company(self, ats: str, slug: str, name: str = "", origin: str = "config",
                    discovered_from: str = "") -> bool:
        """Add a company board to the watch list. Returns True if it was new."""
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO companies (ats, slug, name, origin, discovered_from, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (ats, slug.lower(), name, origin, discovered_from, now()),
        )
        if cur.rowcount == 0 and name:
            self.conn.execute(
                "UPDATE companies SET name = ? WHERE ats = ? AND slug = ? AND name = ''",
                (name, ats, slug.lower()),
            )
        self.conn.commit()
        return cur.rowcount == 1

    def companies(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM companies ORDER BY ats, slug").fetchall()

    def mark_company_fetched(self, company_id: int, error: str | None = None) -> None:
        self.conn.execute(
            "UPDATE companies SET last_fetched_at = ?, last_error = ? WHERE id = ?",
            (now(), error, company_id),
        )
        self.conn.commit()

    # ---- jobs -----------------------------------------------------------------

    def upsert_job(self, job: JobPosting) -> tuple[int, bool]:
        """Store a posting, merging it into an existing row if it is the same job.

        Returns (job id, whether it was new).
        """
        key = dedupe_key(job.company, job.title, job.location)
        stamp = now()
        row = self.conn.execute("SELECT * FROM jobs WHERE dedupe_key = ?", (key,)).fetchone()
        if row is None:
            cur = self.conn.execute(
                "INSERT INTO jobs (dedupe_key, company, title, location, remote, team, url, apply_url, "
                "company_domain, description, posted_at, first_seen_at, last_seen_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    key, job.company, job.title, job.location,
                    None if job.remote is None else int(job.remote),
                    job.team, job.url, job.apply_url, job.company_domain, job.description,
                    job.posted_at.isoformat() if job.posted_at else None, stamp, stamp,
                ),
            )
            job_id, is_new = cur.lastrowid, True
        else:
            job_id, is_new = row["id"], False
            # A second source can fill in what the first one lacked.
            self.conn.execute(
                "UPDATE jobs SET last_seen_at = ?, "
                "description = CASE WHEN description = '' THEN ? ELSE description END, "
                "apply_url = CASE WHEN apply_url = '' THEN ? ELSE apply_url END, "
                "company_domain = CASE WHEN company_domain = '' THEN ? ELSE company_domain END, "
                "team = CASE WHEN team = '' THEN ? ELSE team END, "
                "posted_at = COALESCE(posted_at, ?) "
                "WHERE id = ?",
                (
                    stamp, job.description, job.apply_url, job.company_domain, job.team,
                    job.posted_at.isoformat() if job.posted_at else None, job_id,
                ),
            )
        self.conn.execute(
            "INSERT OR REPLACE INTO job_sightings (source, source_id, job_id, url, seen_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (job.source, job.source_id, job_id, job.url, stamp),
        )
        self.conn.commit()
        return job_id, is_new

    def job(self, job_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()

    def jobs_to_analyze(self, limit: int | None = None) -> list[sqlite3.Row]:
        """Postings not read yet, newest first."""
        sql = "SELECT * FROM jobs WHERE description != '' AND status = 'new' ORDER BY first_seen_at DESC, id DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.conn.execute(sql).fetchall()

    def jobs_to_rescore(self) -> list[sqlite3.Row]:
        """Postings already read, each with its current fit_score, the longest-unscored first."""
        return self.conn.execute(
            "SELECT j.*, a.fit_score FROM jobs j JOIN job_analysis a ON a.job_id = j.id "
            "WHERE j.status NOT IN ('new', 'skipped') ORDER BY a.created_at, j.id"
        ).fetchall()

    def save_analysis(self, job_id: int, model: str, analysis: JobAnalysis, fit_score: int | None,
                      resume: str = "") -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO job_analysis (job_id, model, fit_score, analysis_json, created_at, resume) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (job_id, model, fit_score, analysis.model_dump_json(), now(), resume),
        )
        self.conn.execute("UPDATE jobs SET status = 'analyzed' WHERE id = ? AND status = 'new'", (job_id,))
        self.conn.commit()

    def analysis(self, job_id: int) -> JobAnalysis | None:
        row = self.conn.execute("SELECT analysis_json FROM job_analysis WHERE job_id = ?", (job_id,)).fetchone()
        return JobAnalysis.model_validate_json(row["analysis_json"]) if row else None

    def save_fit(self, job_id: int, analysis: JobAnalysis, fit_score: int | None, resume: str) -> None:
        """Replace the fit result of a posting that has already been read."""
        self.conn.execute(
            "UPDATE job_analysis SET fit_score = ?, analysis_json = ?, resume = ?, created_at = ? WHERE job_id = ?",
            (fit_score, analysis.model_dump_json(), resume, now(), job_id),
        )
        self.conn.commit()

    def analysis_score(self, job_id: int) -> int | None:
        row = self.conn.execute("SELECT fit_score FROM job_analysis WHERE job_id = ?", (job_id,)).fetchone()
        return row["fit_score"] if row else None

    def analysis_resume(self, job_id: int) -> str:
        """The name of the resume profile a job was scored against, or "" if none."""
        row = self.conn.execute("SELECT resume FROM job_analysis WHERE job_id = ?", (job_id,)).fetchone()
        return row["resume"] if row else ""

    def list_jobs(self, min_score: int | None = None, status: str | None = None,
                  limit: int = 50) -> list[sqlite3.Row]:
        sql = (
            "SELECT j.*, a.fit_score, a.resume, "
            "(SELECT group_concat(DISTINCT s.source) FROM job_sightings s WHERE s.job_id = j.id) AS sources "
            "FROM jobs j LEFT JOIN job_analysis a ON a.job_id = j.id WHERE 1 = 1"
        )
        args: list = []
        if min_score is not None:
            sql += " AND a.fit_score >= ?"
            args.append(min_score)
        if status:
            sql += " AND j.status = ?"
            args.append(status)
        sql += " ORDER BY a.fit_score IS NULL, a.fit_score DESC, j.first_seen_at DESC LIMIT ?"
        args.append(limit)
        return self.conn.execute(sql, args).fetchall()

    def set_job_status(self, job_id: int, status: str) -> None:
        self.conn.execute("UPDATE jobs SET status = ? WHERE id = ?", (status, job_id))
        self.conn.commit()

    def set_company_domain(self, job_id: int, domain: str) -> None:
        self.conn.execute(
            "UPDATE jobs SET company_domain = ? WHERE id = ? AND company_domain = ''", (domain, job_id)
        )
        self.conn.commit()

    def jobs_needing_contacts(self, min_score: int, limit: int | None = None) -> list[sqlite3.Row]:
        sql = (
            "SELECT j.*, a.fit_score FROM jobs j JOIN job_analysis a ON a.job_id = j.id "
            "WHERE j.status = 'analyzed' AND a.fit_score >= ? ORDER BY a.fit_score DESC, j.id"
        )
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.conn.execute(sql, (min_score,)).fetchall()

    # ---- contacts ---------------------------------------------------------------

    def save_contact(self, job_id: int, person: Candidate, role: str, rank_score: int | None,
                     rank_reason: str, email_source: str, do_not_contact: bool = False) -> None:
        # An update in place (not a replace) keeps the contact's id, which drafted emails point at.
        self.conn.execute(
            "INSERT INTO contacts (job_id, name, title, role, linkedin_url, email, email_status, "
            "email_source, found_via, rank_score, rank_reason, do_not_contact, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (job_id, name) DO UPDATE SET title = excluded.title, role = excluded.role, "
            "linkedin_url = excluded.linkedin_url, email = excluded.email, email_status = excluded.email_status, "
            "email_source = excluded.email_source, found_via = excluded.found_via, rank_score = excluded.rank_score, "
            "rank_reason = excluded.rank_reason, do_not_contact = excluded.do_not_contact",
            (
                job_id, person.name, person.title, role, person.linkedin_url, person.email,
                person.email_status, email_source, person.found_via, rank_score, rank_reason,
                int(do_not_contact), now(),
            ),
        )
        self.conn.commit()

    def contacts(self, job_id: int | None = None) -> list[sqlite3.Row]:
        sql = (
            "SELECT c.*, j.company, j.title AS job_title FROM contacts c JOIN jobs j ON j.id = c.job_id"
        )
        args: tuple = ()
        if job_id is not None:
            sql += " WHERE c.job_id = ?"
            args = (job_id,)
        sql += " ORDER BY c.job_id, c.rank_score DESC"
        return self.conn.execute(sql, args).fetchall()

    def is_suppressed(self, email: str) -> bool:
        """True if this address was ever marked do-not-contact, for any job."""
        row = self.conn.execute(
            "SELECT 1 FROM contacts WHERE lower(email) = lower(?) AND do_not_contact = 1 LIMIT 1", (email,)
        ).fetchone()
        return row is not None

    # ---- emails ------------------------------------------------------------------

    def contacts_to_draft(self, statuses: tuple[str, ...], job_id: int | None = None,
                          limit: int | None = None) -> list[sqlite3.Row]:
        """Contacts with a usable address that nobody has been drafted an email for yet.

        A person tied to several postings gets one email, not one per posting.
        """
        marks = ", ".join("?" for _ in statuses)
        sql = (
            "SELECT c.*, j.company, j.title AS job_title, a.fit_score FROM contacts c "
            "JOIN jobs j ON j.id = c.job_id LEFT JOIN job_analysis a ON a.job_id = c.job_id "
            f"WHERE c.email != '' AND c.do_not_contact = 0 AND c.email_status IN ({marks}) "
            "AND NOT EXISTS (SELECT 1 FROM emails e WHERE e.contact_id = c.id) "
            "AND NOT EXISTS (SELECT 1 FROM emails e WHERE lower(e.to_email) = lower(c.email) AND e.status != 'rejected') "
            "AND NOT EXISTS (SELECT 1 FROM contacts d WHERE lower(d.email) = lower(c.email) AND d.do_not_contact = 1)"
        )
        args: list = list(statuses)
        if job_id is not None:
            sql += " AND c.job_id = ?"
            args.append(job_id)
        sql += " ORDER BY a.fit_score DESC, c.job_id, c.rank_score DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.conn.execute(sql, args).fetchall()

    def add_email(self, job_id: int, contact_id: int, to_email: str, variant: str, model: str,
                  subject: str, body: str, warnings: str, evidence: str, resume: str = "") -> int:
        cur = self.conn.execute(
            "INSERT INTO emails (job_id, contact_id, to_email, variant, model, subject, body, warnings, "
            "evidence, created_at, resume) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (job_id, contact_id, to_email, variant, model, subject, body, warnings, evidence, now(), resume),
        )
        self.conn.commit()
        return cur.lastrowid

    def set_email_file(self, email_id: int, file_path: str) -> None:
        self.conn.execute("UPDATE emails SET file_path = ? WHERE id = ?", (file_path, email_id))
        self.conn.commit()

    def email(self, email_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT e.*, c.name AS contact_name, c.title AS contact_title, c.role AS contact_role, "
            "j.company, j.title AS job_title FROM emails e JOIN contacts c ON c.id = e.contact_id "
            "JOIN jobs j ON j.id = e.job_id WHERE e.id = ?", (email_id,)
        ).fetchone()

    def emails(self, status: str | None = None) -> list[sqlite3.Row]:
        sql = (
            "SELECT e.*, c.name AS contact_name, c.role AS contact_role, j.company, j.title AS job_title "
            "FROM emails e JOIN contacts c ON c.id = e.contact_id JOIN jobs j ON j.id = e.job_id"
        )
        args: tuple = ()
        if status:
            sql += " WHERE e.status = ?"
            args = (status,)
        return self.conn.execute(sql + " ORDER BY e.id", args).fetchall()

    def decide_email(self, email_id: int, status: str, subject: str | None = None,
                     body: str | None = None) -> None:
        self.conn.execute(
            "UPDATE emails SET status = ?, decided_at = ?, subject = COALESCE(?, subject), "
            "body = COALESCE(?, body) WHERE id = ?",
            (status, now(), subject, body, email_id),
        )
        self.conn.commit()

    def variant_counts(self, role: str) -> dict[str, int]:
        """How many live emails each variant has among contacts in the same role."""
        rows = self.conn.execute(
            "SELECT e.variant, COUNT(*) AS n FROM emails e JOIN contacts c ON c.id = e.contact_id "
            "WHERE c.role = ? AND e.status != 'rejected' GROUP BY e.variant", (role,)
        ).fetchall()
        return {row["variant"]: row["n"] for row in rows}

    # ---- API spend --------------------------------------------------------------

    def log_usage(self, service: str, action: str, credits: float = 0, job_id: int | None = None) -> None:
        self.conn.execute(
            "INSERT INTO api_usage (service, action, credits, job_id, at) VALUES (?, ?, ?, ?, ?)",
            (service, action, credits, job_id, now()),
        )
        self.conn.commit()

    def usage_summary(self, since: str | None = None) -> list[sqlite3.Row]:
        sql = "SELECT service, action, COUNT(*) AS calls, SUM(credits) AS credits FROM api_usage"
        args: tuple = ()
        if since:
            sql += " WHERE at >= ?"
            args = (since,)
        sql += " GROUP BY service, action ORDER BY service, action"
        return self.conn.execute(sql, args).fetchall()

    def counts(self) -> dict[str, int]:
        out = {}
        for row in self.conn.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status"):
            out[f"jobs_{row['status']}"] = row["n"]
        out["companies_watched"] = self.conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
        out["contacts"] = self.conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0]
        for row in self.conn.execute("SELECT status, COUNT(*) AS n FROM emails GROUP BY status"):
            out[f"emails_{row['status']}"] = row["n"]
        return out
