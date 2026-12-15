"""Hunter: find a work address from a name and company, and verify addresses.

Costs: 1 credit per address found, 0.5 per verification, nothing when no address is found.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

import httpx

from .http import ApiError, request
from .models import Candidate

BASE = "https://api.hunter.io/v2"

# Verifier statuses, per Hunter's docs: valid | invalid | accept_all | webmail | disposable | unknown
SENDABLE = {"valid"}


class ClaimedEmail(Exception):
    """Hunter says this person asked for their data not to be processed (HTTP 451)."""


@dataclass
class FoundEmail:
    email: str
    status: str  # valid | accept_all | unknown | "" when Hunter has not verified it
    score: int | None = None
    domain: str = ""


class Hunter:
    def __init__(self, client: httpx.Client, api_key: str,
                 on_usage: Callable[[str, float], None] | None = None, poll_delay: float = 3.0):
        self.client = client
        self.api_key = api_key
        self.on_usage = on_usage or (lambda action, credits: None)
        self.poll_delay = poll_delay

    def _get(self, action: str, path: str, params: dict, ok: tuple[int, ...] = (200,)) -> httpx.Response:
        try:
            response = request(
                self.client, "hunter", "GET", f"{BASE}{path}",
                params={k: v for k, v in params.items() if v not in ("", None)},
                headers={"X-API-KEY": self.api_key}, ok=ok,
            )
        except ApiError as exc:
            if exc.status == 451:
                raise ClaimedEmail() from exc
            raise
        try:
            credits = float(response.headers.get("X-Credits-Used", "0") or 0)
        except ValueError:
            credits = 0.0
        self.on_usage(action, credits)
        return response

    def find_email(self, full_name: str, domain: str = "", company: str = "") -> FoundEmail | None:
        """Look up one person's work address. Returns None when Hunter has no answer."""
        if not (domain or company):
            return None
        try:
            response = self._get("email_finder", "/email-finder", {
                "full_name": full_name,
                "domain": domain,
                "company": "" if domain else company,
            })
        except ApiError as exc:
            if exc.status in (400, 404):  # unknown company or nobody by that name
                return None
            raise
        data = response.json().get("data") or {}
        if not data.get("email"):
            return None
        verification = data.get("verification") or {}
        return FoundEmail(
            email=data["email"],
            status=verification.get("status") or "",
            score=data.get("score"),
            domain=data.get("domain") or "",
        )

    def verify(self, email: str) -> str:
        """Return Hunter's status for an address. "unknown" if it could not be checked."""
        for _ in range(4):
            response = self._get("email_verifier", "/email-verifier", {"email": email}, ok=(200, 202, 222))
            if response.status_code == 200:
                return (response.json().get("data") or {}).get("status") or "unknown"
            if response.status_code == 222:  # the mail server gave an unexpected answer
                return "unknown"
            time.sleep(self.poll_delay)  # 202: still running; asking again is not billed twice
        return "unknown"

    def people(self, domain: str = "", company: str = "", job_titles: list[str] | None = None,
               limit: int = 10) -> list[Candidate]:
        """People at a company, with addresses. The fallback when RocketReach is not set up.

        The Free plan allows at most 10 results per call.
        """
        if not (domain or company):
            return []
        response = self._get("domain_search", "/domain-search", {
            "domain": domain,
            "company": "" if domain else company,
            "type": "personal",
            "job_titles": ",".join(job_titles or []),
            "limit": limit,
        })
        data = response.json().get("data") or {}
        people = []
        for item in data.get("emails") or []:
            name = " ".join(part for part in (item.get("first_name"), item.get("last_name")) if part)
            if not name or not item.get("value"):
                continue
            people.append(Candidate(
                name=name,
                title=item.get("position") or "",
                linkedin_url=item.get("linkedin") or "",
                email=item["value"],
                email_status=(item.get("verification") or {}).get("status") or "",
                found_via="hunter",
            ))
        return people
