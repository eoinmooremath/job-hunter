"""JSearch (RapidAPI): keyword search across Google for Jobs, which includes LinkedIn postings.

Needs RAPIDAPI_KEY. Each page of results costs one request.
"""

from __future__ import annotations

from urllib.parse import urlparse

import httpx

from ..config import JSearchSettings, Search
from ..http import request
from ..models import JobPosting
from .ats import _parse_time

HOST = "jsearch.p.rapidapi.com"


def _domain(website: str | None) -> str:
    if not website:
        return ""
    host = urlparse(website if "//" in website else f"https://{website}").hostname or ""
    return host.lower().removeprefix("www.")


def parse_item(item: dict) -> JobPosting | None:
    title = (item.get("job_title") or "").strip()
    company = (item.get("employer_name") or "").strip()
    if not title or not company:
        return None
    location = item.get("job_location") or ", ".join(
        part for part in (item.get("job_city"), item.get("job_state")) if part
    )
    apply_link = item.get("job_apply_link") or ""
    links = [apply_link] + [opt.get("apply_link") or "" for opt in item.get("apply_options") or []]
    return JobPosting(
        source="jsearch",
        source_id=str(item.get("job_id") or apply_link),
        company=company,
        title=title,
        location=location or "",
        country=item.get("job_country") or "",
        remote=item.get("job_is_remote"),
        url=item.get("job_google_link") or apply_link,
        apply_url=apply_link,
        apply_links=[link for link in dict.fromkeys(links) if link],
        company_domain=_domain(item.get("employer_website")),
        description=(item.get("job_description") or "").strip(),
        posted_at=_parse_time(item.get("job_posted_at_datetime_utc")),
    )


def search(client: httpx.Client, api_key: str, query: Search, settings: JSearchSettings) -> list[JobPosting]:
    text = f"{query.keywords} in {query.location}" if query.location else query.keywords
    jobs: list[JobPosting] = []
    for page in range(1, settings.pages + 1):
        response = request(
            client, "jsearch", "GET", f"https://{HOST}/search",
            params={
                "query": text,
                "page": page,
                "num_pages": 1,
                "date_posted": settings.date_posted,
                "country": settings.country,
            },
            headers={"X-RapidAPI-Key": api_key, "X-RapidAPI-Host": HOST},
        )
        items = response.json().get("data") or []
        jobs.extend(job for job in map(parse_item, items) if job)
        if not items:
            break
    return jobs
