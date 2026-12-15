"""Wellfound (formerly AngelList Talent) startup job listings through a third-party Apify actor.

Wellfound has no public API and blocks plain scraping, so this uses an Apify actor (set in
config; by default `blackfalcondata~wellfound-scraper`, about $0.003 a job). Needs APIFY_TOKEN.
The actor runs one search per keyword phrase: once for remote jobs, and once for each city slug
in `locations`. Remote jobs that do not accept applicants from one of `remote_countries` are
dropped here, since their location text alone would pass the "Remote" filter.
"""

from __future__ import annotations

import time
from typing import Callable
from urllib.parse import urlparse

import httpx

from ..config import Search, WellfoundSettings
from ..models import JobPosting
from .apify_linkedin import _first, _run
from .ats import _parse_time


def _domain(url: str) -> str:
    host = urlparse(url if "//" in url else f"https://{url}").netloc.lower()
    return host.removeprefix("www.")


def parse_item(item: dict, remote_countries: list[str]) -> JobPosting | None:
    title, company = _first(item, "title"), _first(item, "companyName")
    if not title or not company:
        return None
    remote = bool(item.get("remote"))
    accepted = [str(c) for c in item.get("acceptedRemoteLocations") or []]
    places = [str(p) for p in item.get("locationNames") or []]
    if remote:
        if accepted and remote_countries and not any(
            wanted.lower() in place.lower() for place in accepted for wanted in remote_countries
        ):
            return None  # remote, but only from countries the user cannot work from
        location = f"Remote ({', '.join(accepted)})" if accepted else "Remote"
    else:
        location = ", ".join(places)
    description = item.get("description")
    if isinstance(description, dict):  # descriptionFormat "all" gives every variant
        description = description.get("text") or description.get("markdown") or ""
    url = _first(item, "portalUrl", "detailUrl")
    return JobPosting(
        source="wellfound",
        source_id=_first(item, "id", "slug") or url,
        company=company,
        title=title,
        location=location,
        country=_first(item, "jobAddressCountry"),
        remote=remote,
        url=url,
        apply_url=url,
        company_domain=_domain(_first(item, "companyWebsite")) if _first(item, "companyWebsite") else "",
        description=str(description or ""),
        posted_at=_parse_time(_first(item, "postedAt", "datePosted")),
    )


def search(client: httpx.Client, token: str, queries: list[Search], settings: WellfoundSettings,
           max_wait: float = 900.0, sleep: Callable[[float], None] = time.sleep) -> list[JobPosting]:
    keywords = list(dict.fromkeys(q.keywords.strip() for q in queries if q.keywords.strip()))
    base = {
        "maxResults": settings.max_results_per_search,
        "enrichDetail": True,  # the full description, needed for scoring
        "descriptionFormat": "text",
        **({"experienceLevel": settings.experience_level} if settings.experience_level else {}),
        **settings.extra_input,
    }
    runs = []
    for phrase in keywords:
        if settings.remote:
            runs.append({**base, "query": phrase, "remote": True})
        if settings.locations:
            runs.append({**base, "query": phrase, "location": list(settings.locations)})
    jobs: list[JobPosting] = []
    for actor_input in runs:
        items = _run(client, token, settings.actor, actor_input, max_wait, sleep)
        jobs.extend(job for job in (parse_item(i, settings.remote_countries) for i in items) if job)
    return jobs
