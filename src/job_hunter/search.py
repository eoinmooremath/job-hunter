"""Find who holds a role at a company from Google results for public LinkedIn profiles.

Queries go through SerpApi (needs SERPAPI_KEY); each query is one billed search. LinkedIn
itself is never contacted: everything comes from the search engine's own result page.
"""

from __future__ import annotations

import re
from typing import Callable

import httpx

from .dedupe import norm_company
from .http import ApiError, request
from .models import Candidate, JobAnalysis
from .text import has_term

URL = "https://serpapi.com/search"
PROFILE_LINK = re.compile(r"^https?://(?:[a-z]{2,3}\.)?linkedin\.com/in/[^/?#]+", re.I)
_LABEL = re.compile(r"^[A-Z][a-z]+:\s")

# A team name this broad adds nothing to a search that already names the company.
GENERIC_TEAMS = {
    "data", "engineering", "product", "design", "sales", "marketing", "operations", "finance",
    "people", "hr", "legal", "support", "research", "technology", "it", "general",
}


class SerpApi:
    def __init__(self, client: httpx.Client, api_key: str,
                 on_usage: Callable[[str, float], None] | None = None):
        self.client = client
        self.api_key = api_key
        self.on_usage = on_usage or (lambda action, credits: None)

    def google(self, query: str, results: int = 10) -> list[dict]:
        response = request(self.client, "serpapi", "GET", URL, params={
            "engine": "google", "q": query, "hl": "en", "gl": "us", "num": results,
            "api_key": self.api_key,
        })
        data = response.json()
        error = data.get("error")
        if error:
            if "any results" in error:  # SerpApi reports an empty result page as an error
                return []
            raise ApiError("serpapi", response.status_code, error)
        self.on_usage("search", 1)
        return data.get("organic_results") or []


def _quoted_or(terms: list[str], limit: int = 4) -> str:
    cleaned = [t.replace('"', "").strip() for t in terms]
    return " OR ".join(f'"{t}"' for t in cleaned[:limit] if t)


def build_queries(company: str, analysis: JobAnalysis, limit: int) -> list[str]:
    """Hiring-manager titles first, then recruiters, then the team by name if it is distinctive."""
    company = company.replace('"', "").strip()
    queries = []
    if analysis.hiring_manager_titles:
        queries.append(f'"{company}" {_quoted_or(analysis.hiring_manager_titles)} site:linkedin.com/in')
    if analysis.recruiter_titles:
        queries.append(f'"{company}" {_quoted_or(analysis.recruiter_titles)} site:linkedin.com/in')
    team = analysis.team.replace('"', "").strip()
    if team and team.lower() not in GENERIC_TEAMS:
        queries.append(f'"{company}" "{team}" director OR head OR manager OR lead site:linkedin.com/in')
    return queries[: max(limit, 0)]


def clean_name(raw: str) -> str:
    """"Daniel Hernandez, M.A." -> "Daniel Hernandez". Returns "" if no full name is shown."""
    name = re.sub(r"\([^)]*\)", " ", raw)  # maiden names and nicknames in brackets
    name = name.split(",")[0]  # credentials after a comma
    name = re.sub(r"\b(ph\.?d|mba|cfa|cpa|pmp|m\.?a|m\.?s|md)\.?$", "", name.strip(), flags=re.I)
    words = name.split()
    if len(words) < 2 or len(words) > 5:
        return ""
    if len(words[-1].rstrip(".")) < 2:  # "Megha P.": a surname reduced to an initial cannot be looked up
        return ""
    return " ".join(words)


def _profile_line(item: dict) -> list[str]:
    """Google's "City, Region · Title · Company" line under a profile result, split into parts."""
    rich = item.get("rich_snippet") or {}
    groups = [
        (rich.get("top") or {}).get("extensions"),
        (rich.get("bottom") or {}).get("extensions"),
        item.get("extensions"),
    ]
    for group in groups:
        if not group:
            continue
        parts = [p.strip() for entry in group for p in str(entry).split(" · ") if p.strip()]
        parts = [p for p in parts if not re.search(r"followers|connections", p, re.I)]
        if len(parts) >= 2:
            return parts
    # Some responses carry the line at the start of the snippet instead.
    snippet = item.get("snippet") or ""
    if " · " in snippet:
        parts = [p.strip() for p in snippet.split(" · ")[:3]]
        labelled = any(_LABEL.match(p) for p in parts)  # "Experience: Ramp · Education: ..." is a different layout
        if len(parts) >= 2 and not labelled and all(0 < len(p) <= 60 for p in parts):
            return parts
    return []


_PLACE = re.compile(
    r"\b(United States|USA|Area|Metropolitan|Greater|County|Bay Area|Remote|"
    r"Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Georgia|Hawaii|Idaho|"
    r"Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|"
    r"Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|New York|"
    r"North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|"
    r"South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|West Virginia|Wisconsin|Wyoming|"
    r"District of Columbia|Canada|United Kingdom|India)\b"
)
_ROLE_WORD = re.compile(r"\b(engineer|manager|director|head|lead|recruiter|scientist|architect|vp|president|"
                        r"founder|officer|partner|analyst|developer|designer|staff|principal|talent)\b", re.I)


def _looks_like_place(text: str) -> bool:
    """True for "New York, New York, United States" or "San Francisco Bay Area", not for a job title."""
    return bool(_PLACE.search(text)) and not _ROLE_WORD.search(text)


def _labelled(snippet: str, label: str) -> str:
    """Read one field from Google's other layout: "Experience: Ramp · Location: New York · ..."."""
    match = re.search(rf"{label}:\s*([^·]+)", snippet)
    return match.group(1).strip(" .…") if match else ""


def parse_result(item: dict, company: str) -> Candidate | None:
    """Turn one search result into a candidate, or None if it is not a current employee's profile."""
    link = item.get("link") or ""
    if not PROFILE_LINK.match(link):
        return None
    heading = re.sub(r"\s*[|·]\s*LinkedIn\s*$", "", item.get("title") or "")
    raw_name, _, headline = re.sub(r"\s[–—]\s", " - ", heading).partition(" - ")
    name = clean_name(raw_name)
    if not name:
        return None
    headline = headline.strip(" .…")
    snippet = " ".join((item.get("snippet") or "").split())

    location = title = employer = ""
    line = _profile_line(item)
    if len(line) >= 3:
        location, title, employer = line[0], line[1], line[2]
    elif len(line) == 2:
        # Two parts are "Title · Company", or "Location · Company" when the title is left out.
        if _looks_like_place(line[0]):
            location, employer = line
        else:
            title, employer = line
    else:
        employer = _labelled(snippet, "Experience")
        location = _labelled(snippet, "Location")

    wanted = norm_company(company)
    if employer:
        current = norm_company(employer)
        if wanted not in current and current not in wanted:
            return None  # the profile's current employer is somewhere else: they have left
    elif not (has_term(headline, company) or has_term(snippet, company)):
        return None  # nothing ties this person to the company

    if not title:
        # "Senior Director of Engineering at Ramp" -> "Senior Director of Engineering"
        title = re.split(r"\s+(?:at|@)\s+", headline, maxsplit=1, flags=re.I)[0].strip()
        if norm_company(title) == wanted:
            title = ""
    return Candidate(
        name=name,
        title=title,
        location=location,
        linkedin_url=link.split("?")[0],
        found_via="web_search",
        note=" / ".join(part for part in (headline, snippet[:220]) if part),
    )


def find_people(serp: SerpApi, company: str, analysis: JobAnalysis, max_queries: int,
                results_per_query: int = 10) -> list[Candidate]:
    people = []
    for query in build_queries(company, analysis, max_queries):
        for item in serp.google(query, results_per_query):
            person = parse_result(item, company)
            if person:
                people.append(person)
    return people
