"""SQLite storage. One file holds postings, analysis, contacts and API spend."""

from __future__ import annotations

import json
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
    # Sending and tracking (sending.py, the dashboard).
    ("emails", "scheduled_at", "TEXT"),                          # UTC; NULL means "at the next send run"
    ("emails", "message_id", "TEXT NOT NULL DEFAULT ''"),        # the Message-ID header it was sent with
    ("emails", "outcome", "TEXT NOT NULL DEFAULT ''"),           # set by hand: see OUTCOMES
    ("emails", "send_error", "TEXT NOT NULL DEFAULT ''"),        # why the last attempt failed
    # Other jobs at the same company the email also names (JSON list of job ids): one cold email
    # per person, even when they were found for several postings (drafting.fold_shared_contacts).
    ("emails", "also_jobs", "TEXT NOT NULL DEFAULT '[]'"),
    # Who a contact is to the opening (people.py): manager | director | executive | recruiter | peer | ...
    ("contacts", "relation", "TEXT NOT NULL DEFAULT ''"),
    ("contacts", "title_source", "TEXT NOT NULL DEFAULT ''"),    # profile: read from their LinkedIn profile
    ("contacts", "hiring", "INTEGER NOT NULL DEFAULT 0"),        # their profile or a post says they are hiring
]

# What happened after an email was sent, set by hand from the dashboard.
OUTCOMES = ("replied", "callback", "interview", "not_interested", "bounced")

# Things that happened to an email, oldest first: approved, scheduled, sent, send_failed, reply,
# outcome, note. `ref` holds an outside id (a reply's Message-ID) so nothing is recorded twice.
EVENTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS email_events (
    id INTEGER PRIMARY KEY,
    email_id INTEGER NOT NULL REFERENCES emails (id),
    kind TEXT NOT NULL,
    at TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    ref TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS email_events_email ON email_events (email_id);
"""

# Application packets (applying/packets.py): every field of a job's application form with a
# proposed answer, held for the user to check. Approving one only marks it ready for the user to
# submit by hand on the real form; nothing in the program submits an application.
APPLICATIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs (id),
    ats TEXT NOT NULL,                             -- ashby | greenhouse | lever
    posting_url TEXT NOT NULL DEFAULT '',
    apply_url TEXT NOT NULL DEFAULT '',           -- the real form, where the user submits it themselves
    resume TEXT NOT NULL DEFAULT '',              -- resume profile the answers were drafted from
    resume_file TEXT NOT NULL DEFAULT '',         -- the file to upload
    model TEXT NOT NULL DEFAULT '',               -- the model that drafted free-text answers, if any
    packet_json TEXT NOT NULL,                    -- the packet: every field, answer, source and warning
    status TEXT NOT NULL DEFAULT 'draft',         -- draft | approved (ready to submit by hand) | rejected | submitted
    file_path TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    decided_at TEXT,
    submitted_at TEXT                             -- set by hand once the user has submitted it themselves
);
CREATE INDEX IF NOT EXISTS applications_job ON applications (job_id);
"""


# Freshness. The fit score says how well a job matches; it never changes with age. Priority is
# what orders the work: fit, less a penalty once a posting is over a week old (half a point a
# day, at most FRESHNESS_MAX_PENALTY), so a new lead goes ahead of an old one that fits as well.
# Age counts from the posting date, or from when the job was first seen if it has none.
FRESHNESS_GRACE_DAYS = 7
FRESHNESS_POINTS_PER_DAY = 0.5
FRESHNESS_MAX_PENALTY = 20
AGE_SQL = ("(julianday('now') - COALESCE(julianday(j.posted_at), julianday(j.first_seen_at), julianday('now')))")
PRIORITY_SQL = (
    f"(a.fit_score - MIN({FRESHNESS_MAX_PENALTY}.0, "
    f"MAX(0.0, {AGE_SQL} - {FRESHNESS_GRACE_DAYS}) * {FRESHNESS_POINTS_PER_DAY}))"
)
FRESHNESS_COLUMNS = f"CAST({AGE_SQL} AS INTEGER) AS age_days, CAST(ROUND({PRIORITY_SQL}) AS INTEGER) AS priority"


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
        self.conn.executescript(EVENTS_SCHEMA)
        self.conn.executescript(APPLICATIONS_SCHEMA)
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
            f"SELECT j.*, a.fit_score, a.resume, {FRESHNESS_COLUMNS}, "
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
        sql += f" ORDER BY a.fit_score IS NULL, {PRIORITY_SQL} DESC, a.fit_score DESC, j.first_seen_at DESC LIMIT ?"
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
            f"SELECT j.*, a.fit_score, {FRESHNESS_COLUMNS} FROM jobs j JOIN job_analysis a ON a.job_id = j.id "
            f"WHERE j.status = 'analyzed' AND a.fit_score >= ? ORDER BY {PRIORITY_SQL} DESC, a.fit_score DESC, j.id"
        )
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.conn.execute(sql, (min_score,)).fetchall()

    # ---- contacts ---------------------------------------------------------------

    def save_contact(self, job_id: int, person: Candidate, role: str, rank_score: int | None,
                     rank_reason: str, email_source: str, do_not_contact: bool = False, relation: str = "") -> None:
        # An update in place (not a replace) keeps the contact's id, which drafted emails point at.
        self.conn.execute(
            "INSERT INTO contacts (job_id, name, title, role, linkedin_url, email, email_status, "
            "email_source, found_via, rank_score, rank_reason, do_not_contact, created_at, relation, "
            "title_source, hiring) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (job_id, name) DO UPDATE SET title = excluded.title, role = excluded.role, "
            "linkedin_url = excluded.linkedin_url, email = excluded.email, email_status = excluded.email_status, "
            "email_source = excluded.email_source, found_via = excluded.found_via, rank_score = excluded.rank_score, "
            "rank_reason = excluded.rank_reason, do_not_contact = excluded.do_not_contact, "
            "relation = excluded.relation, title_source = excluded.title_source, hiring = excluded.hiring",
            (
                job_id, person.name, person.title, role, person.linkedin_url, person.email,
                person.email_status, email_source, person.found_via, rank_score, rank_reason,
                int(do_not_contact), now(), relation, person.title_source, int(person.hiring),
            ),
        )
        self.conn.commit()

    def update_contact_identity(self, contact_id: int, title: str, title_source: str, role: str, relation: str,
                                rank_score: int, rank_reason: str, hiring: bool) -> None:
        """Re-labelling an existing contact (contacts --recheck); the address is left alone."""
        self.conn.execute(
            "UPDATE contacts SET title = ?, title_source = ?, role = ?, relation = ?, rank_score = ?, "
            "rank_reason = ?, hiring = ? WHERE id = ?",
            (title, title_source, role, relation, rank_score, rank_reason, int(hiring), contact_id))
        self.conn.commit()

    def contacts(self, job_id: int | None = None) -> list[sqlite3.Row]:
        sql = (
            "SELECT c.*, j.company, j.title AS job_title, COALESCE(NULLIF(j.url, ''), j.apply_url) AS job_url FROM contacts c JOIN jobs j ON j.id = c.job_id"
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
            "SELECT c.*, j.company, j.title AS job_title, COALESCE(NULLIF(j.url, ''), j.apply_url) AS job_url, a.fit_score FROM contacts c "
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
        sql += f" ORDER BY {PRIORITY_SQL} DESC, a.fit_score DESC, c.job_id, c.rank_score DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.conn.execute(sql, args).fetchall()

    def shared_contacts(self, statuses: tuple[str, ...]) -> list[sqlite3.Row]:
        """Contacts with no email of their own whose address already has one about a different job
        at the same company: the person was found again for another posting there. One row per
        (contact, that email), oldest email first."""
        marks = ", ".join("?" for _ in statuses)
        return self.conn.execute(
            "SELECT c.id AS contact_id, c.name, c.email AS address, c.job_id AS new_job_id, "
            "e.id AS email_id, e.status AS email_status, e.job_id AS email_job_id, e.also_jobs, e.sent_at, "
            "e.file_path FROM contacts c JOIN jobs jc ON jc.id = c.job_id "
            "JOIN emails e ON lower(e.to_email) = lower(c.email) AND e.status != 'rejected' "
            "JOIN jobs je ON je.id = e.job_id "
            f"WHERE c.email != '' AND c.do_not_contact = 0 AND c.email_status IN ({marks}) "
            "AND e.job_id != c.job_id AND lower(je.company) = lower(jc.company) "
            "AND NOT EXISTS (SELECT 1 FROM emails o WHERE o.contact_id = c.id) "
            "ORDER BY e.id", list(statuses)).fetchall()

    def set_also_jobs(self, email_id: int, job_ids: list[int], body: str | None = None,
                      warnings: str | None = None) -> None:
        self.conn.execute("UPDATE emails SET also_jobs = ?, body = COALESCE(?, body), "
                          "warnings = COALESCE(?, warnings) WHERE id = ?",
                          (json.dumps(job_ids), body, warnings, email_id))
        self.conn.commit()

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
            "SELECT e.*, c.name AS contact_name, c.title AS contact_title, c.role AS contact_role, c.relation AS contact_relation, "
            "j.company, j.title AS job_title, COALESCE(NULLIF(j.url, ''), j.apply_url) AS job_url FROM emails e JOIN contacts c ON c.id = e.contact_id "
            "JOIN jobs j ON j.id = e.job_id WHERE e.id = ?", (email_id,)
        ).fetchone()

    def emails(self, status: str | None = None) -> list[sqlite3.Row]:
        sql = (
            "SELECT e.*, c.name AS contact_name, c.role AS contact_role, c.relation AS contact_relation, j.company, j.title AS job_title, COALESCE(NULLIF(j.url, ''), j.apply_url) AS job_url "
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

    # ---- dashboard reads ------------------------------------------------------------

    def analysis_row(self, job_id: int) -> sqlite3.Row | None:
        """The stored analysis as it is on disk, without parsing it into a model (its shape changes)."""
        return self.conn.execute("SELECT * FROM job_analysis WHERE job_id = ?", (job_id,)).fetchone()

    def job_companies(self) -> list[tuple[str, int]]:
        """(company, number of jobs), A to Z."""
        return [(r[0], r[1]) for r in self.conn.execute(
            "SELECT company, COUNT(*) FROM jobs GROUP BY company ORDER BY LOWER(company)")]

    def job_rows(self, min_score: int | None = None, status: str | None = None,
                 limit: int = 500, company: str | None = None) -> list[sqlite3.Row]:
        """Jobs with fit, resume and how far outreach has got on each."""
        sql = (
            f"SELECT j.*, a.fit_score, a.resume, {FRESHNESS_COLUMNS}, "
            "(SELECT COUNT(*) FROM contacts c WHERE c.job_id = j.id) AS n_contacts, "
            "(SELECT COUNT(*) FROM emails e WHERE e.job_id = j.id) AS n_emails, "
            "(SELECT COUNT(*) FROM emails e WHERE e.job_id = j.id AND e.status = 'sent') AS n_sent "
            "FROM jobs j LEFT JOIN job_analysis a ON a.job_id = j.id WHERE 1 = 1"
        )
        args: list = []
        if min_score is not None:
            sql += " AND a.fit_score >= ?"
            args.append(min_score)
        if status:
            sql += " AND j.status = ?"
            args.append(status)
        if company:
            sql += " AND j.company = ?"
            args.append(company)
        sql += f" ORDER BY a.fit_score IS NULL, {PRIORITY_SQL} DESC, a.fit_score DESC, j.first_seen_at DESC LIMIT ?"
        args.append(limit)
        return self.conn.execute(sql, args).fetchall()

    def job_statuses(self) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT DISTINCT status FROM jobs ORDER BY status")]

    def emails_for_job(self, job_id: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT e.*, c.name AS contact_name, c.role AS contact_role, c.relation AS contact_relation, j.company, j.title AS job_title, COALESCE(NULLIF(j.url, ''), j.apply_url) AS job_url "
            "FROM emails e JOIN contacts c ON c.id = e.contact_id JOIN jobs j ON j.id = e.job_id "
            "WHERE e.job_id = ? ORDER BY e.id", (job_id,)
        ).fetchall()

    def outreach_log(self) -> list[sqlite3.Row]:
        """Emails that went out or failed to, newest first, with their latest event."""
        return self.conn.execute(
            "SELECT e.*, c.name AS contact_name, c.title AS contact_title, c.role AS contact_role, c.relation AS contact_relation, "
            "j.company, j.title AS job_title, COALESCE(NULLIF(j.url, ''), j.apply_url) AS job_url, "
            "(SELECT kind FROM email_events v WHERE v.email_id = e.id ORDER BY v.at DESC, v.id DESC LIMIT 1) "
            "AS last_event, "
            "(SELECT at FROM email_events v WHERE v.email_id = e.id ORDER BY v.at DESC, v.id DESC LIMIT 1) "
            "AS last_event_at "
            "FROM emails e JOIN contacts c ON c.id = e.contact_id JOIN jobs j ON j.id = e.job_id "
            "WHERE e.status IN ('sent', 'sending', 'failed') "
            "ORDER BY COALESCE(e.sent_at, e.decided_at) DESC, e.id DESC"
        ).fetchall()

    # ---- sending ------------------------------------------------------------------

    def update_email_text(self, email_id: int, subject: str, body: str) -> None:
        """Replace a draft's text. Only drafts can change: approved text is what gets sent."""
        self.conn.execute(
            "UPDATE emails SET subject = ?, body = ? WHERE id = ? AND status = 'draft'", (subject, body, email_id)
        )
        self.conn.commit()

    def schedule_email(self, email_id: int, scheduled_at: str | None) -> None:
        """Set (or clear, with None) when an email may be sent, as a UTC ISO time."""
        self.conn.execute(
            "UPDATE emails SET scheduled_at = ? WHERE id = ? AND status IN ('draft', 'approved')",
            (scheduled_at, email_id),
        )
        self.conn.commit()

    def approved_unsent(self) -> list[sqlite3.Row]:
        """Approved emails still waiting to go, the soonest first (no time set counts as soonest)."""
        return self.conn.execute(
            "SELECT e.*, c.name AS contact_name, c.role AS contact_role, c.relation AS contact_relation, c.do_not_contact, "
            "j.company, j.title AS job_title, COALESCE(NULLIF(j.url, ''), j.apply_url) AS job_url "
            "FROM emails e JOIN contacts c ON c.id = e.contact_id JOIN jobs j ON j.id = e.job_id "
            "WHERE e.status = 'approved' AND e.sent_at IS NULL "
            "ORDER BY e.scheduled_at IS NOT NULL, e.scheduled_at, e.id"
        ).fetchall()

    def due_emails(self, now_utc: str) -> list[sqlite3.Row]:
        """Approved, unsent emails whose time has come: no time set, or a time at or before now."""
        return [row for row in self.approved_unsent()
                if row["scheduled_at"] is None or row["scheduled_at"] <= now_utc]

    def sent_count_since(self, since_utc: str) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM emails WHERE (status = 'sent' AND sent_at >= ?) OR status = 'sending'",
            (since_utc,),
        ).fetchone()[0]

    def address_already_sent(self, address: str, other_than: int) -> bool:
        """True if some other email to this address has gone out already."""
        row = self.conn.execute(
            "SELECT 1 FROM emails WHERE lower(to_email) = lower(?) AND id != ? "
            "AND (status IN ('sent', 'sending', 'in_drafts') OR sent_at IS NOT NULL) LIMIT 1", (address, other_than)
        ).fetchone()
        return row is not None

    def is_suppressed_for_sending(self, address: str) -> bool:
        """Do-not-contact anywhere, or an earlier email to this address bounced or was declined."""
        if self.is_suppressed(address):
            return True
        row = self.conn.execute(
            "SELECT 1 FROM emails WHERE lower(to_email) = lower(?) AND outcome IN ('bounced', 'not_interested') "
            "LIMIT 1", (address,)
        ).fetchone()
        return row is not None

    def mark_sent(self, email_id: int, message_id: str, sent_at: str) -> None:
        self.conn.execute(
            "UPDATE emails SET status = 'sent', message_id = ?, sent_at = ?, send_error = '' WHERE id = ?",
            (message_id, sent_at, email_id),
        )
        self.add_event(email_id, "sent", message_id, at=sent_at)

    def mark_send_failed(self, email_id: int, error: str) -> None:
        """Park a failed email as 'failed'. It is not tried again until a person retries it."""
        self.conn.execute(
            "UPDATE emails SET status = 'failed', send_error = ? WHERE id = ?", (error, email_id)
        )
        self.add_event(email_id, "send_failed", error)

    def claim_for_sending(self, email_id: int) -> bool:
        """Move an approved, unsent email to 'sending' just before it is handed to the mail server.

        Only one run can win the claim. If the program dies between handing it over and recording
        the result, the email stays 'sending' and is never sent again by itself: a person checks
        the Sent folder and settles it with resolve_sending.
        """
        cur = self.conn.execute(
            "UPDATE emails SET status = 'sending' WHERE id = ? AND status = 'approved' AND sent_at IS NULL",
            (email_id,),
        )
        self.conn.commit()
        return cur.rowcount == 1

    def resolve_sending(self, email_id: int, was_sent: bool) -> bool:
        """Settle an email left 'sending' by a run that died: it went out, or it did not (then 'failed')."""
        row = self.conn.execute("SELECT status FROM emails WHERE id = ?", (email_id,)).fetchone()
        if row is None or row["status"] != "sending":
            return False
        if was_sent:
            self.mark_sent(email_id, "", now())
            self.add_event(email_id, "note", "marked sent by hand after an interrupted run; "
                                             "the sent time is when it was marked")
        else:
            self.mark_send_failed(email_id, "not sent: an interrupted run, checked by hand")
        return True

    # ---- Gmail drafts and follow-ups ------------------------------------------------

    def mark_in_drafts(self, email_id: int, message_id: str) -> bool:
        """An approved email was saved to Gmail Drafts for the person to send from Gmail themselves.

        It leaves the send queue ('in_drafts'), so no send run will also send it.
        """
        cur = self.conn.execute(
            "UPDATE emails SET status = 'in_drafts', message_id = ? WHERE id = ? AND status = 'approved' "
            "AND sent_at IS NULL", (message_id, email_id),
        )
        self.conn.commit()
        if cur.rowcount:
            self.add_event(email_id, "gmail_draft", "saved to Gmail Drafts; send it from Gmail")
        return cur.rowcount == 1

    def drafts_back_to_queue(self, email_id: int) -> bool:
        """Take an email out of Gmail-drafts tracking and back to approved (the Gmail draft itself stays)."""
        cur = self.conn.execute(
            "UPDATE emails SET status = 'approved', message_id = '' WHERE id = ? AND status = 'in_drafts'", (email_id,)
        )
        self.conn.commit()
        if cur.rowcount:
            self.add_event(email_id, "note", "taken out of Gmail drafts tracking; back in the send queue")
        return cur.rowcount == 1

    def emails_in_drafts(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT e.*, c.name AS contact_name, c.role AS contact_role, c.relation AS contact_relation, j.company, j.title AS job_title, COALESCE(NULLIF(j.url, ''), j.apply_url) AS job_url "
            "FROM emails e JOIN contacts c ON c.id = e.contact_id JOIN jobs j ON j.id = e.job_id "
            "WHERE e.status = 'in_drafts' ORDER BY e.decided_at, e.id"
        ).fetchall()

    def mark_sent_from_gmail(self, email_id: int, message_id: str, sent_at: str) -> bool:
        """Record that an email saved to Gmail Drafts was sent from Gmail (found in Sent Mail)."""
        row = self.conn.execute("SELECT status FROM emails WHERE id = ?", (email_id,)).fetchone()
        if row is None or row["status"] != "in_drafts":
            return False
        self.mark_sent(email_id, message_id, sent_at)
        return True

    def followups_due(self, sent_before_utc: str) -> list[sqlite3.Row]:
        """Sent emails with no answer and no outcome, sent before the cutoff, not yet followed up."""
        return self.conn.execute(
            "SELECT e.*, c.name AS contact_name, c.role AS contact_role, c.relation AS contact_relation, c.do_not_contact, "
            "j.company, j.title AS job_title, COALESCE(NULLIF(j.url, ''), j.apply_url) AS job_url FROM emails e JOIN contacts c ON c.id = e.contact_id "
            "JOIN jobs j ON j.id = e.job_id "
            "WHERE e.status = 'sent' AND e.outcome = '' AND e.sent_at <= ? AND c.do_not_contact = 0 "
            "AND NOT EXISTS (SELECT 1 FROM email_events v WHERE v.email_id = e.id "
            "AND v.kind IN ('reply', 'bounce', 'followed_up')) "
            "ORDER BY e.sent_at, e.id", (sent_before_utc,)
        ).fetchall()

    def retry_failed(self, email_id: int) -> bool:
        """Put a failed email back in the approved queue. Returns False if it was not failed."""
        cur = self.conn.execute(
            "UPDATE emails SET status = 'approved', send_error = '' WHERE id = ? AND status = 'failed' "
            "AND sent_at IS NULL", (email_id,)
        )
        self.conn.commit()
        if cur.rowcount:
            self.add_event(email_id, "retry", "put back in the send queue")
        return cur.rowcount == 1

    # ---- what happened next ---------------------------------------------------------

    def add_event(self, email_id: int, kind: str, note: str = "", ref: str = "", at: str | None = None) -> bool:
        """Record an event. With `ref`, an event of the same kind and ref is recorded only once."""
        if ref and self.conn.execute(
            "SELECT 1 FROM email_events WHERE kind = ? AND ref = ? LIMIT 1", (kind, ref)
        ).fetchone():
            return False
        self.conn.execute(
            "INSERT INTO email_events (email_id, kind, at, note, ref) VALUES (?, ?, ?, ?, ?)",
            (email_id, kind, at or now(), note, ref),
        )
        self.conn.commit()
        return True

    def events(self, email_id: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM email_events WHERE email_id = ? ORDER BY at, id", (email_id,)
        ).fetchall()

    def set_outcome(self, email_id: int, outcome: str, note: str = "") -> None:
        if outcome and outcome not in OUTCOMES:
            raise ValueError(f"unknown outcome {outcome!r}")
        self.conn.execute("UPDATE emails SET outcome = ? WHERE id = ?", (outcome, email_id))
        self.add_event(email_id, "outcome", f"{outcome or 'cleared'}" + (f": {note}" if note else ""))

    def sent_email_by_message_id(self, message_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM emails WHERE message_id = ? AND message_id != '' LIMIT 1", (message_id.strip(),)
        ).fetchone()

    def sent_emails_to(self, address: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM emails WHERE lower(to_email) = lower(?) AND status = 'sent' ORDER BY sent_at DESC",
            (address,),
        ).fetchall()

    # ---- outreach numbers --------------------------------------------------------------

    def outreach_counts(self) -> dict[str, int]:
        one = lambda sql: self.conn.execute(sql).fetchone()[0]  # noqa: E731
        replied = ("(e.outcome IN ('replied', 'callback', 'interview', 'not_interested') OR EXISTS "
                   "(SELECT 1 FROM email_events v WHERE v.email_id = e.id AND v.kind = 'reply'))")
        return {
            "jobs": one("SELECT COUNT(*) FROM jobs"),
            "jobs_scored": one("SELECT COUNT(*) FROM job_analysis WHERE fit_score IS NOT NULL"),
            "contacts": one("SELECT COUNT(*) FROM contacts"),
            "contacts_with_address": one("SELECT COUNT(*) FROM contacts WHERE email != '' AND do_not_contact = 0"),
            "sent": one("SELECT COUNT(*) FROM emails WHERE status = 'sent'"),
            "replied": one(f"SELECT COUNT(*) FROM emails e WHERE e.status = 'sent' AND {replied}"),
            "callbacks": one("SELECT COUNT(*) FROM emails WHERE status = 'sent' AND outcome IN ('callback', 'interview')"),
            "interviews": one("SELECT COUNT(*) FROM emails WHERE status = 'sent' AND outcome = 'interview'"),
            "bounced": one("SELECT COUNT(*) FROM emails WHERE status = 'sent' AND outcome = 'bounced'"),
        }

    def email_status_counts(self) -> dict[str, int]:
        return {row["status"]: row["n"] for row in
                self.conn.execute("SELECT status, COUNT(*) AS n FROM emails GROUP BY status")}

    def variant_results(self) -> list[sqlite3.Row]:
        """Per role and variant: emails sent, bounced, and answered in any way (a reply or an outcome)."""
        return self.conn.execute(
            "SELECT c.role, e.variant, COUNT(*) AS sent, "
            "SUM(e.outcome = 'bounced') AS bounced, "
            "SUM(e.outcome IN ('replied', 'callback', 'interview', 'not_interested') OR EXISTS "
            "(SELECT 1 FROM email_events v WHERE v.email_id = e.id AND v.kind = 'reply')) AS replied, "
            "SUM(e.outcome IN ('callback', 'interview')) AS callbacks, "
            "SUM(e.outcome = 'interview') AS interviews "
            "FROM emails e JOIN contacts c ON c.id = e.contact_id WHERE e.status = 'sent' "
            "GROUP BY c.role, e.variant ORDER BY c.role, e.variant"
        ).fetchall()

    # ---- application packets ------------------------------------------------------------

    def add_application(self, job_id: int, ats: str, posting_url: str, apply_url: str, resume: str,
                        resume_file: str, model: str, packet_json: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO applications (job_id, ats, posting_url, apply_url, resume, resume_file, model, packet_json, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (job_id, ats, posting_url, apply_url, resume, resume_file, model, packet_json, now()),
        )
        self.conn.commit()
        return cur.lastrowid

    def replace_application(self, app_id: int, posting_url: str, apply_url: str, resume: str, resume_file: str,
                            model: str, packet_json: str) -> None:
        """Rebuild a draft packet in place, keeping its id."""
        self.conn.execute(
            "UPDATE applications SET posting_url = ?, apply_url = ?, resume = ?, resume_file = ?, model = ?, "
            "packet_json = ?, created_at = ? WHERE id = ? AND status = 'draft'",
            (posting_url, apply_url, resume, resume_file, model, packet_json, now(), app_id),
        )
        self.conn.commit()

    def set_application_file(self, app_id: int, file_path: str) -> None:
        self.conn.execute("UPDATE applications SET file_path = ? WHERE id = ?", (file_path, app_id))
        self.conn.commit()

    def update_application_packet(self, app_id: int, packet_json: str, resume_file: str | None = None) -> None:
        """Replace a draft packet's answers. Only drafts change: approved answers are what the user enters."""
        self.conn.execute(
            "UPDATE applications SET packet_json = ?, resume_file = COALESCE(?, resume_file) "
            "WHERE id = ? AND status = 'draft'", (packet_json, resume_file, app_id)
        )
        self.conn.commit()

    def application(self, app_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT a.*, j.company, j.title AS job_title, COALESCE(NULLIF(j.url, ''), j.apply_url) AS job_url, j.location AS job_location FROM applications a "
            "JOIN jobs j ON j.id = a.job_id WHERE a.id = ?", (app_id,)
        ).fetchone()

    def applications(self, status: str | None = None) -> list[sqlite3.Row]:
        sql = ("SELECT a.*, j.company, j.title AS job_title, COALESCE(NULLIF(j.url, ''), j.apply_url) AS job_url, j.location AS job_location FROM applications a "
               "JOIN jobs j ON j.id = a.job_id")
        args: tuple = ()
        if status:
            sql += " WHERE a.status = ?"
            args = (status,)
        return self.conn.execute(sql + " ORDER BY a.id", args).fetchall()

    def live_application_for_job(self, job_id: int) -> sqlite3.Row | None:
        """The job's packet that is not rejected, if any (there is at most one)."""
        return self.conn.execute(
            "SELECT * FROM applications WHERE job_id = ? AND status != 'rejected' ORDER BY id DESC LIMIT 1", (job_id,)
        ).fetchone()

    def decide_application(self, app_id: int, status: str, submitted_at: str | None = None) -> None:
        """Set a packet's status. 'submitted' also records when the user submitted it by hand."""
        stamp = now()
        self.conn.execute(
            "UPDATE applications SET status = ?, decided_at = ?, "
            "submitted_at = CASE WHEN ? = 'submitted' THEN ? ELSE NULL END WHERE id = ?",
            (status, stamp, status, submitted_at or stamp, app_id),
        )
        self.conn.commit()

    def application_counts(self) -> dict[str, int]:
        """Packets by status, and how many were submitted by hand in the last 7 and 30 days."""
        out = {row["status"]: row["n"] for row in
               self.conn.execute("SELECT status, COUNT(*) AS n FROM applications GROUP BY status")}
        for days in (7, 30):
            out[f"submitted_{days}d"] = self.conn.execute(
                "SELECT COUNT(*) FROM applications WHERE status = 'submitted' "
                f"AND julianday(submitted_at) >= julianday('now') - {days}").fetchone()[0]
        return out

    def sightings(self, job_id: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM job_sightings WHERE job_id = ? ORDER BY seen_at DESC", (job_id,)
        ).fetchall()
