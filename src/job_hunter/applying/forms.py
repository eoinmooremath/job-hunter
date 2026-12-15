"""One shape for an application form, whichever job board it comes from.

Each board describes its form differently (Ashby through the GraphQL its job page calls,
Greenhouse in its board API with `?questions=true`, Lever only in the HTML of its apply page).
The parsers in ashby.py, greenhouse.py and lever.py turn each into an ApplicationForm, so the
filling step never needs to know which board it is looking at.

Nothing in this package submits an application or talks to a board's submit endpoint. The forms
are read; the answers are written to a file for a person to check and enter themselves.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

# What kind of input a field is, in the board's terms turned into ours.
Kind = Literal[
    "text",          # one line
    "long_text",     # a paragraph
    "email",
    "phone",
    "url",
    "number",
    "date",
    "boolean",       # yes or no
    "select",        # pick one option
    "multi_select",  # pick any number of options
    "location",      # a place, often a search box on the form
    "file",          # an upload (resume, cover letter)
    "unknown",
]

# Standard fields every board has under its own name. `system` holds one of these.
SYSTEM_FIELDS = (
    "name", "first_name", "last_name", "preferred_name", "email", "phone", "location", "resume",
    "cover_letter", "linkedin", "github", "website", "twitter", "current_company",
)


class Option(BaseModel):
    label: str
    value: str  # what the board stores; often the same as the label


class FormField(BaseModel):
    key: str                      # the board's id for the field (Ashby path, Greenhouse/Lever input name)
    label: str
    kind: Kind = "unknown"
    required: bool = False
    description: str = ""         # help text under the label, as plain text
    section: str = ""             # the heading the field sits under on the form
    options: list[Option] = Field(default_factory=list)
    system: str = ""              # one of SYSTEM_FIELDS when the board marks it as a standard field
    voluntary: bool = False       # part of a voluntary survey (EEO, demographics): never filled
    raw_type: str = ""            # the board's own type name, for debugging and later boards
    alt_keys: list[str] = Field(default_factory=list)  # other inputs of the same question (e.g. paste resume text)


class ApplicationForm(BaseModel):
    ats: Literal["ashby", "greenhouse", "lever"]
    company_slug: str
    posting_id: str
    title: str = ""
    posting_url: str = ""         # the job page
    apply_url: str = ""           # the page with the real form, where the person submits it themselves
    source_url: str = ""          # where the form description was read from
    fields: list[FormField] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)  # anything about the form worth telling the person
    fetched_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))

    def field(self, key: str) -> FormField | None:
        return next((f for f in self.fields if f.key == key), None)


class FormError(Exception):
    """The form could not be read: the posting is gone, or the board changed its format."""


# ---- where a posting lives ---------------------------------------------------------------

_POSTING_PATTERNS = [
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([\w.%-]+)/([0-9a-f-]{36})", re.I)),
    ("lever", re.compile(r"jobs(?:\.eu)?\.lever\.co/([\w.-]+)/([0-9a-f-]{36})", re.I)),
    ("greenhouse", re.compile(r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io/([\w-]+)/jobs/(\d+)", re.I)),
    ("greenhouse", re.compile(r"greenhouse\.io/embed/job_app\?(?=.*\bfor=([\w-]+))(?=.*\btoken=(\d+))", re.I)),
]


def posting_from_url(url: str) -> tuple[str, str, str] | None:
    """(ats, company slug, posting id) for a posting on Ashby, Greenhouse or Lever, else None."""
    for ats, pattern in _POSTING_PATTERNS:
        match = pattern.search(url or "")
        if match:
            return ats, match.group(1).lower(), match.group(2)
    return None


def posting_from_sighting(source: str, source_id: str) -> tuple[str, str, str] | None:
    """The same from a stored sighting: the board feeds store their ids as "slug:posting id"."""
    if source in ("ashby", "greenhouse", "lever") and ":" in source_id:
        slug, posting_id = source_id.split(":", 1)
        if slug and posting_id:
            return source, slug.lower(), posting_id
    return None


def plain(value: str | None) -> str:
    """Board text (often HTML with non-breaking spaces) as one tidy line or paragraph."""
    from ..text import html_to_text

    return " ".join(html_to_text(value or "").split())
