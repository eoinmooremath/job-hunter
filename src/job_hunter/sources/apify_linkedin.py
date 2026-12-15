"""LinkedIn job listings through a third-party Apify actor.

The actor reads the pages LinkedIn shows to signed-out visitors, so no LinkedIn account is
involved. Needs APIFY_TOKEN. The actor is set in config; output field names differ between
actors, so the parser accepts the common spellings.
"""

from __future__ import annotations

import httpx

from ..config import ApifyLinkedInSettings, Search
from ..http import request
from ..models import JobPosting
from ..text import html_to_text
from .ats import _parse_time


def _first(item: dict, *keys: str) -> str:
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
    return ""


def parse_item(item: dict) -> JobPosting | None:
    title = _first(item, "title", "jobTitle", "position")
    company = _first(item, "company", "companyName", "organization")
    if not title or not company:
        return None
    url = _first(item, "url", "jobUrl", "link")
    apply_url = _first(item, "applyUrl", "applyLink", "externalApplyUrl")
    description = _first(item, "descriptionText", "description") or html_to_text(item.get("descriptionHtml"))
    location = _first(item, "location", "jobLocation")
    return JobPosting(
        source="apify_linkedin",
        source_id=_first(item, "jobId", "id") or url,
        company=company,
        title=title,
        location=location,
        remote=True if "remote" in location.lower() else None,
        url=url,
        apply_url=apply_url or url,
        apply_links=[apply_url] if apply_url else [],
        description=description,
        posted_at=_parse_time(_first(item, "postedDate", "postedAt", "publishedAt")),
    )


def search(client: httpx.Client, token: str, queries: list[Search],
           settings: ApifyLinkedInSettings) -> list[JobPosting]:
    """Run the actor once per location (it takes several keywords but one location per run)."""
    by_location: dict[str, list[str]] = {}
    for query in queries:
        by_location.setdefault(query.location, []).append(query.keywords)

    jobs: list[JobPosting] = []
    for location, keywords in by_location.items():
        actor_input = {
            "keywords": keywords,
            "location": location,
            "postedWithin": settings.posted_within,
            "sortBy": "date",
            "includeDetails": True,
            "maxJobsPerSearch": settings.max_jobs_per_search,
            "proxy": {"useApifyProxy": True},
            **settings.extra_input,
        }
        response = request(
            client, "apify", "POST",
            f"https://api.apify.com/v2/actors/{settings.actor}/run-sync-get-dataset-items",
            params={"clean": "true", "format": "json"},
            headers={"Authorization": f"Bearer {token}"},
            json=actor_input,
            ok=(200, 201),
            retries=0,  # a retry would start, and bill, a second run
            timeout=330.0,  # the endpoint itself gives up after 300 seconds
        )
        items = response.json()
        jobs.extend(job for job in map(parse_item, items if isinstance(items, list) else []) if job)
    return jobs
