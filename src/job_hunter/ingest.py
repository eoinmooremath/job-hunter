"""Phase 1, step 1: pull postings from every enabled source, filter, dedupe and store them."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Mapping

import httpx

from .config import Config, Filters
from .db import Database
from .http import ApiError
from .models import JobPosting
from .sources import apify_linkedin, apify_wellfound, jsearch
from .sources.ats import board_from_url, fetch_board
from .text import has_any_term


@dataclass
class IngestReport:
    fetched: int = 0
    kept: int = 0
    new: int = 0
    boards_discovered: int = 0
    errors: list[str] = field(default_factory=list)


def passes_filters(job: JobPosting, filters: Filters, today: datetime | None = None,
                   check_age: bool = True) -> bool:
    """Apply the free checks from config.

    `check_age` is off for company job boards: a role listed there is open now, however long
    ago it was first published. Aggregator results can be stale, so age matters for those.
    """
    if filters.title_include and not has_any_term(job.title, filters.title_include):
        return False
    if has_any_term(job.title, filters.title_exclude):
        return False
    where = " ".join(part for part in (job.location, job.country, "Remote" if job.remote else "") if part)
    if filters.location_include and not has_any_term(where, filters.location_include):
        return False
    if has_any_term(f"{job.location} {job.country}", filters.location_exclude):
        return False
    if check_age and filters.max_age_days is not None and job.posted_at is not None:
        today = today or datetime.now(timezone.utc)
        if today - job.posted_at > timedelta(days=filters.max_age_days):
            return False
    return True


def _store(db: Database, config: Config, jobs: list[JobPosting], report: IngestReport,
           from_board: bool) -> None:
    for job in jobs:
        report.fetched += 1
        if not passes_filters(job, config.filters, check_age=not from_board):
            continue
        report.kept += 1
        _, is_new = db.upsert_job(job)
        report.new += int(is_new)
        if not from_board:
            # A relevant posting whose apply link sits on a known board tells us where
            # that company lists all its roles, so we can poll it directly from now on.
            for link in [job.apply_url, job.url, *job.apply_links]:
                board = board_from_url(link)
                if board and db.add_company(board[0], board[1], name=job.company, origin="discovered",
                                            discovered_from=job.source):
                    report.boards_discovered += 1


def ingest(db: Database, config: Config, client: httpx.Client, env: Mapping[str, str],
           only: set[str] | None = None, log: Callable[[str], None] = print,
           pause: float = 0.5) -> IngestReport:
    """Run every enabled source (or just those named in `only`)."""
    report = IngestReport()

    def wanted(name: str, enabled: bool) -> bool:
        return name in only if only else enabled

    for entry in config.watchlist:
        db.add_company(entry.ats, entry.slug, entry.name, origin="config")

    if wanted("ats", config.sources.ats.enabled):
        for company in db.companies():
            label = f"{company['ats']}/{company['slug']}"
            try:
                jobs = fetch_board(client, company["ats"], company["slug"], company["name"])
            except ApiError as exc:
                db.mark_company_fetched(company["id"], error=str(exc))
                report.errors.append(f"{label}: {exc}")
                continue
            db.mark_company_fetched(company["id"])
            before = report.kept
            _store(db, config, jobs, report, from_board=True)
            log(f"  {label}: {len(jobs)} open roles, {report.kept - before} match your filters")
            time.sleep(pause)

    if wanted("jsearch", config.sources.jsearch.enabled):
        key = env.get("RAPIDAPI_KEY", "")
        if not key:
            report.errors.append("jsearch: RAPIDAPI_KEY is not set")
        for query in config.searches if key else []:
            try:
                jobs = jsearch.search(client, key, query, config.sources.jsearch)
            except ApiError as exc:
                report.errors.append(f"jsearch '{query.keywords}': {exc}")
                continue
            db.log_usage("jsearch", "search", credits=config.sources.jsearch.pages)
            before = report.kept
            _store(db, config, jobs, report, from_board=False)
            log(f"  jsearch '{query.keywords}': {len(jobs)} results, {report.kept - before} match your filters")

    if wanted("apify_linkedin", config.sources.apify_linkedin.enabled):
        token = env.get("APIFY_TOKEN", "")
        if not token:
            report.errors.append("apify_linkedin: APIFY_TOKEN is not set")
        elif config.searches:
            try:
                jobs = apify_linkedin.search(client, token, config.searches, config.sources.apify_linkedin)
            except ApiError as exc:
                report.errors.append(f"apify_linkedin: {exc}")
            else:
                db.log_usage("apify", "linkedin_jobs", credits=len(jobs))
                before = report.kept
                _store(db, config, jobs, report, from_board=False)
                log(f"  linkedin (apify): {len(jobs)} results, {report.kept - before} match your filters")

    if wanted("wellfound", config.sources.wellfound.enabled):
        token = env.get("APIFY_TOKEN", "")
        if not token:
            report.errors.append("wellfound: APIFY_TOKEN is not set")
        elif config.searches:
            try:
                jobs = apify_wellfound.search(client, token, config.searches, config.sources.wellfound)
            except ApiError as exc:
                report.errors.append(f"wellfound: {exc}")
            else:
                db.log_usage("apify", "wellfound_jobs", credits=len(jobs))
                before = report.kept
                _store(db, config, jobs, report, from_board=False)
                log(f"  wellfound (apify): {len(jobs)} results, {report.kept - before} match your filters")

    return report
