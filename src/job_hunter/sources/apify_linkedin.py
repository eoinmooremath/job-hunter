"""LinkedIn job listings through a third-party Apify actor.

The actor reads the pages LinkedIn shows to signed-out visitors, so no LinkedIn account is
involved. Needs APIFY_TOKEN. The actor is set in config; output field names differ between
actors, so the parser accepts the common spellings.
"""

from __future__ import annotations

import time
from typing import Callable

import httpx

from ..config import ApifyLinkedInSettings, Search
from ..http import ApiError, request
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


API = "https://api.apify.com/v2"
FINISHED = {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"}


def _start(client: httpx.Client, url: str, auth: dict, actor_input: dict,
           sleep: Callable[[float], None], attempts: int = 4) -> dict:
    """Start a run. Retried only when the connection could not be opened, since then the request
    never reached Apify and no run was started; any later failure is not retried."""
    for attempt in range(attempts):
        try:
            response = client.post(url, headers=auth, json=actor_input, timeout=60.0)
        except httpx.ConnectError as exc:
            if attempt == attempts - 1:
                raise ApiError("apify", None, f"could not connect: {exc}") from exc
            sleep(2 * (attempt + 1))
            continue
        except httpx.HTTPError as exc:
            raise ApiError("apify", None, f"{exc or type(exc).__name__}; a run may have started, "
                                          "so check the Apify console before running again") from exc
        if response.status_code not in (200, 201):
            raise ApiError("apify", response.status_code, response.text[:300])
        return response.json()["data"]
    raise AssertionError("unreachable")


def _run(client: httpx.Client, token: str, actor: str, actor_input: dict, max_wait: float,
         sleep: Callable[[float], None]) -> list[dict]:
    """Start one actor run, wait for it, and return its dataset items.

    Each call is short, so a dropped connection costs one retry of a status check instead of a
    whole run. Only the start is never retried: a retry there could start, and bill, a second run.
    """
    auth = {"Authorization": f"Bearer {token}"}
    started = _start(client, f"{API}/acts/{actor}/runs", auth, actor_input, sleep)
    run_id, waited = started["id"], 0.0
    status = started.get("status", "")
    while status not in FINISHED:
        if waited >= max_wait:
            raise ApiError("apify", None, f"run {run_id} still {status} after {int(waited)} seconds; "
                                          "it keeps running on Apify and its results can be fetched later")
        # waitForFinish holds the request open up to 60 seconds and returns as soon as the run ends.
        run = request(client, "apify", "GET", f"{API}/actor-runs/{run_id}", headers=auth,
                      params={"waitForFinish": 60}, retries=3, timeout=90.0).json()["data"]
        status = run.get("status", "")
        waited += 60
        if status not in FINISHED:
            sleep(1)
    if status != "SUCCEEDED":
        raise ApiError("apify", None, f"run {run_id} ended {status}")
    items = request(client, "apify", "GET", f"{API}/actor-runs/{run_id}/dataset/items", headers=auth,
                    params={"clean": "true", "format": "json"}, retries=3, timeout=120.0).json()
    return items if isinstance(items, list) else []


def search(client: httpx.Client, token: str, queries: list[Search], settings: ApifyLinkedInSettings,
           max_wait: float = 900.0, sleep: Callable[[float], None] = time.sleep) -> list[JobPosting]:
    """Run the actor once per location (it takes several keywords but one location per run)."""
    groups: dict[tuple[str, tuple[str, ...]], list[str]] = {}
    for query in queries:
        groups.setdefault((query.location, tuple(sorted(query.workplace_types))), []).append(query.keywords)

    jobs: list[JobPosting] = []
    for (location, workplace), keywords in groups.items():
        actor_input = {
            "keywords": keywords,
            "location": location,
            **({"workplaceTypes": list(workplace)} if workplace else {}),
            "postedWithin": settings.posted_within,
            "sortBy": "date",
            "includeDetails": True,
            "maxJobsPerSearch": settings.max_jobs_per_search,
            "proxy": {"useApifyProxy": True},
            **settings.extra_input,
        }
        items = _run(client, token, settings.actor, actor_input, max_wait, sleep)
        for job in filter(None, map(parse_item, items)):
            if workplace == ("remote",):
                # Only remote jobs were asked for, so say so where the location filter can see it.
                job.remote = True
                if "remote" not in job.location.lower():
                    job.location = f"{job.location} (Remote)".strip()
            jobs.append(job)
    return jobs
