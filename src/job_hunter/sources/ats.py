"""Public job-board feeds from Greenhouse, Lever and Ashby. No key needed.

Each feed returns every open role at one company, so callers filter afterwards.
"""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

from ..http import request
from ..models import JobPosting
from ..text import html_to_text

ATS_HOSTS = ("greenhouse.io", "lever.co", "ashbyhq.com")

# Apply links that reveal which board a company uses, and its slug on that board.
_BOARD_PATTERNS = [
    ("greenhouse", re.compile(r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io/embed/job_app\?(?:.*&)?for=([\w-]+)", re.I)),
    ("greenhouse", re.compile(r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io/([\w-]+)", re.I)),
    ("lever", re.compile(r"jobs(?:\.eu)?\.lever\.co/([\w.-]+)", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([\w.%-]+)", re.I)),
]
_NOT_SLUGS = {"embed", "api", "v1", "include"}


def board_from_url(url: str) -> tuple[str, str] | None:
    """Return (ats, slug) if the URL points at a Greenhouse, Lever or Ashby board."""
    for ats, pattern in _BOARD_PATTERNS:
        match = pattern.search(url or "")
        if match and match.group(1).lower() not in _NOT_SLUGS:
            return ats, match.group(1).lower()
    return None


def _parse_time(value) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (ValueError, OSError, OverflowError):
        return None


def _own_domain(url: str) -> str:
    """The company's own domain, when a posting is hosted on it rather than on the board."""
    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    if not host or host.endswith(ATS_HOSTS):
        return ""
    return host


def fetch_greenhouse(client: httpx.Client, slug: str, name: str = "") -> list[JobPosting]:
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
    data = request(client, "greenhouse", "GET", url, params={"content": "true"}).json()
    jobs = []
    for item in data.get("jobs", []):
        location = (item.get("location") or {}).get("name") or ""
        departments = item.get("departments") or []
        link = item.get("absolute_url") or ""
        jobs.append(JobPosting(
            source="greenhouse",
            source_id=f"{slug}:{item.get('id')}",
            company=item.get("company_name") or name or slug,
            title=(item.get("title") or "").strip(),
            location=location,
            remote=True if "remote" in location.lower() else None,
            team=departments[0].get("name", "") if departments else "",
            url=link,
            apply_url=link,
            company_domain=_own_domain(link),
            # Greenhouse sends the description as entity-escaped HTML.
            description=html_to_text(html.unescape(item.get("content") or "")),
            posted_at=_parse_time(item.get("first_published") or item.get("updated_at")),
        ))
    return jobs


def fetch_lever(client: httpx.Client, slug: str, name: str = "") -> list[JobPosting]:
    url = f"https://api.lever.co/v0/postings/{slug}"
    data = request(client, "lever", "GET", url, params={"mode": "json"}).json()
    jobs = []
    for item in data if isinstance(data, list) else []:
        categories = item.get("categories") or {}
        parts = [item.get("descriptionPlain") or html_to_text(item.get("description"))]
        for section in item.get("lists") or []:
            parts.append(f"{section.get('text', '')}\n{html_to_text(section.get('content'))}")
        parts.append(item.get("additionalPlain") or html_to_text(item.get("additional")))
        workplace = (item.get("workplaceType") or "").lower()
        jobs.append(JobPosting(
            source="lever",
            source_id=f"{slug}:{item.get('id')}",
            company=name or slug,
            title=(item.get("text") or "").strip(),
            location=categories.get("location") or "",
            country=item.get("country") or "",
            remote=True if workplace == "remote" else (False if workplace in ("on-site", "onsite", "hybrid") else None),
            team=categories.get("team") or categories.get("department") or "",
            url=item.get("hostedUrl") or "",
            apply_url=item.get("applyUrl") or item.get("hostedUrl") or "",
            description="\n\n".join(p.strip() for p in parts if p and p.strip()),
            posted_at=_parse_time(item.get("createdAt")),
        ))
    return jobs


def fetch_ashby(client: httpx.Client, slug: str, name: str = "") -> list[JobPosting]:
    url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    data = request(client, "ashby", "GET", url, params={"includeCompensation": "true"}).json()
    jobs = []
    for item in data.get("jobs", []):
        if item.get("isListed") is False:
            continue
        address = ((item.get("address") or {}).get("postalAddress") or {})
        jobs.append(JobPosting(
            source="ashby",
            source_id=f"{slug}:{item.get('id')}",
            company=name or slug,
            title=(item.get("title") or "").strip(),
            location=item.get("location") or "",
            country=address.get("addressCountry") or "",
            remote=item.get("isRemote"),
            team=item.get("team") or item.get("department") or "",
            url=item.get("jobUrl") or "",
            apply_url=item.get("applyUrl") or item.get("jobUrl") or "",
            description=item.get("descriptionPlain") or html_to_text(item.get("descriptionHtml")),
            posted_at=_parse_time(item.get("publishedAt")),
        ))
    return jobs


FETCHERS = {"greenhouse": fetch_greenhouse, "lever": fetch_lever, "ashby": fetch_ashby}


def fetch_board(client: httpx.Client, ats: str, slug: str, name: str = "") -> list[JobPosting]:
    return FETCHERS[ats](client, slug, name)
