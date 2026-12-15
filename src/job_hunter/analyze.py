"""Phase 1, step 2: have the model read each new posting and check the right resume against it."""

from __future__ import annotations

from typing import Callable

from . import fit
from .config import Config
from .db import Database
from .llm import Analyst, LLMError


def _result(score: int | None, checks, profile_name: str) -> str:
    if score is None:
        return "no requirements found, not scored"
    text = f"fit {score} against the {profile_name} resume ({fit.tally(checks)})"
    dropped = fit.thrown_out(checks)
    if dropped:
        text += f"; {dropped} claim{'s' if dropped != 1 else ''} without a real resume passage thrown out"
    return text


def analyze_jobs(db: Database, analyst: Analyst, config: Config, limit: int | None = None,
                 log: Callable[[str], None] = print, rescore: bool = False) -> tuple[int, int]:
    """Read postings that have not been read yet and score each one. Returns (done, failed).

    Each posting is checked against the resume its title selects (see Config.pick_resume), and
    that choice is stored with the analysis so the email is later drafted from the same resume.
    The score comes from the requirement checklist (see fit.py), never from the model directly.

    `rescore` then checks every posting read earlier again, from the requirements already stored
    for it: the posting is not re-read. Use it after changing a resume or the scoring. The ones
    scored longest ago go first, and `limit` covers new and rescored postings together.
    """
    done = failed = 0
    earlier = db.jobs_to_rescore() if rescore else []  # listed first, so it excludes this run's new ones

    for job in db.jobs_to_analyze(limit):
        profile = config.pick_resume(job["title"])
        resume = profile.read()
        label = f"  #{job['id']} {job['company']} - {job['title']}"
        try:
            analysis = analyst.analyze_job(job, resume)
        except LLMError as exc:
            if exc.fatal:
                raise
            failed += 1
            log(f"{label}: {exc}")
            continue
        score = fit.fit_score(analysis.checks) if resume else None
        db.save_analysis(job["id"], analyst.parse_model, analysis, score, resume=profile.name if resume else "")
        db.log_usage("model", "analyze_job", job_id=job["id"])
        done += 1
        log(f"{label}: " + (_result(score, analysis.checks, profile.name) if resume else "no resume, not scored"))

    for job in earlier:
        if limit is not None and done + failed >= limit:
            break
        profile = config.pick_resume(job["title"])
        resume = profile.read()
        label = f"  #{job['id']} {job['company']} - {job['title']}"
        analysis = db.analysis(job["id"])
        if analysis is None or not resume:
            log(f"{label}: no resume at {profile.path}, left as it was")
            continue
        try:
            analysis.checks = analyst.score_fit(job, analysis, resume)
        except LLMError as exc:
            if exc.fatal:
                raise
            failed += 1
            log(f"{label}: {exc}")
            continue
        score = fit.fit_score(analysis.checks)
        db.save_fit(job["id"], analysis, score, resume=profile.name)
        db.log_usage("model", "score_fit", job_id=job["id"])
        done += 1
        before = "unscored" if job["fit_score"] is None else job["fit_score"]
        log(f"{label}: was {before}, now {_result(score, analysis.checks, profile.name)}")
    return done, failed
