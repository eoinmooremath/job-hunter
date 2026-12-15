"""RocketReach: find who holds a given title at a company, and (as a paid fallback) their work address.

Searching returns names and titles without contact details. A lookup returns addresses and
uses one lookup/export credit, so callers keep lookups to a minimum.
"""

from __future__ import annotations

import time
from typing import Callable

import httpx

from .dedupe import norm_company
from .http import request
from .models import Candidate

BASE = "https://api.rocketreach.co/api/v2"
DONE = {"complete", "failed"}


def _profiles(payload) -> list[dict]:
    """The API documents a bare list; its guides show {"profiles": [...]}. Accept both."""
    if isinstance(payload, dict):
        payload = payload.get("profiles") or []
    return [p for p in payload if isinstance(p, dict)] if isinstance(payload, list) else []


def work_email(profile: dict) -> tuple[str, str] | None:
    """Pick a work address from a looked-up profile. Returns (address, status) or None.

    Personal addresses are never returned: outreach goes to people at work only.
    """
    listed = [e for e in profile.get("emails") or [] if isinstance(e, dict) and e.get("email")]
    professional = {
        e["email"].lower(): (e.get("smtp_valid") or "unknown")
        for e in listed if (e.get("type") or "").lower() == "professional"
    }
    for key in ("recommended_professional_email", "current_work_email"):
        address = (profile.get(key) or "").lower()
        if address and professional.get(address, "unknown") != "invalid":
            return address, _status(professional.get(address, "unknown"))
    for address, validity in professional.items():
        if validity == "valid":
            return address, "valid"
    for address, validity in professional.items():
        if validity != "invalid":
            return address, _status(validity)
    return None


def _status(smtp_valid: str) -> str:
    """Map RocketReach's smtp_valid values onto the status names used everywhere else."""
    return {"valid": "valid", "accept-all": "accept_all", "invalid": "invalid"}.get(smtp_valid, "unknown")


class RocketReach:
    def __init__(self, client: httpx.Client, api_key: str,
                 on_usage: Callable[[str, float], None] | None = None,
                 poll_delay: float = 3.0, poll_tries: int = 8):
        self.client = client
        self.api_key = api_key
        self.on_usage = on_usage or (lambda action, credits: None)
        self.poll_delay = poll_delay
        self.poll_tries = poll_tries

    def _headers(self) -> dict:
        return {"Api-Key": self.api_key}

    def _search(self, query: dict, page_size: int) -> list[dict]:
        response = request(
            self.client, "rocketreach", "POST", f"{BASE}/person/search",
            json={"start": 1, "page_size": page_size, "query": query},
            headers=self._headers(), ok=(200, 201),
        )
        self.on_usage("search", 0)
        return _profiles(response.json())

    def search(self, company: str, domain: str, titles: list[str], page_size: int = 10) -> list[Candidate]:
        """People currently at the company whose title matches any of `titles`."""
        if not titles:
            return []
        if domain:
            profiles = self._search({"current_title": titles, "company_domain": [domain]}, page_size)
        else:
            profiles = self._search({"current_title": titles, "current_employer": [f'"{company}"']}, page_size)
            if not profiles:
                # No exact-name match: search loosely, then keep only the right employer.
                loose = self._search({"current_title": titles, "current_employer": [company]}, page_size)
                wanted = norm_company(company)
                profiles = [p for p in loose if norm_company(p.get("current_employer") or "") == wanted]
        people = []
        for profile in profiles:
            if not profile.get("name") or profile.get("suppressed"):
                continue
            people.append(Candidate(
                name=profile["name"],
                title=profile.get("current_title") or "",
                location=profile.get("location") or "",
                linkedin_url=profile.get("linkedin_url") or "",
                found_via="rocketreach",
                rocketreach_id=profile.get("id"),
                employer_domain=(profile.get("current_employer_domain") or "").lower(),
            ))
        return people

    def lookup(self, profile_id: int) -> dict:
        """Retrieve one profile's contact details. Uses one lookup credit."""
        response = request(
            self.client, "rocketreach", "GET", f"{BASE}/person/lookup",
            params={"id": profile_id}, headers=self._headers(),
        )
        self.on_usage("lookup", 1)
        profile = response.json()
        tries = 0
        while (profile.get("status") or "").lower() not in DONE and tries < self.poll_tries:
            time.sleep(self.poll_delay)
            tries += 1
            status = request(
                self.client, "rocketreach", "GET", f"{BASE}/person/checkStatus",
                params={"ids": profile_id}, headers=self._headers(),
            )
            found = [p for p in _profiles(status.json()) if p.get("id") == profile_id]
            if found:
                profile = found[0]
        return profile
