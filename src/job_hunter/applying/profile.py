"""The applicant profile: standard answers the user writes once, in data/applicant.yaml.

Every answer the filler gives without the model comes from this file. Voluntary demographic
questions (gender, race, veteran status, disability) are answered only from the optional
`demographics` section, which holds the user's own answers; a question it does not cover is left
blank, and nothing is guessed. Agreements and consents are ticked only if the user sets
`consents.agree_to_all`, and each one is still flagged for them to read.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, ValidationError

DEFAULT_PATH = "data/applicant.yaml"


class Location(BaseModel):
    city: str = ""
    region: str = ""    # state, province or county
    country: str = ""

    def text(self) -> str:
        return ", ".join(p for p in (self.city, self.region, self.country) if p)


class WorkAuthorization(BaseModel):
    """Where the user may work. A country not listed is left for the user to answer."""

    country: str                  # "United States", "Ireland", "European Union", ...
    authorized: bool | None = None
    needs_sponsorship: bool | None = None


class CustomAnswer(BaseModel):
    """An answer the user wrote for a kind of question, chosen when the label contains any of `match`
    (or, with `exact`, when the label is one of them, ignoring case and spacing)."""

    match: list[str]
    answer: str
    note: str = ""
    exact: bool = False   # set on answers saved from a form, so "Email" matches only "Email"

    def matches(self, label: str) -> str | None:
        """The `match` entry that fits this label, if any."""
        plain = " ".join(label.lower().split())
        for m in self.match:
            want = " ".join(m.lower().split())
            if want and (plain == want if self.exact else want in plain):
                return m
        return None


class Demographics(BaseModel):
    """The user's own answers to voluntary self-identification questions. Blank means "leave it blank".

    Written by the user, never inferred: a question about something not given here (for example
    pronouns or sexual orientation) is left for them on the form.
    """

    gender: str = ""              # as you would pick it, e.g. "Male", "Female", "Non-binary"
    race: str = ""                # e.g. "White", "Asian", "Black or African American"
    hispanic_or_latino: str = ""  # "Yes" or "No"
    ethnicity: str = ""           # free description, for text questions and wider option lists
    veteran: str = ""             # e.g. "I am not a protected veteran"
    disability: str = ""          # "Yes" or "No"
    pronouns: str = ""
    sexual_orientation: str = ""
    lgbtq: str = ""               # "Yes", "No" or a decline option's wording


class Consents(BaseModel):
    # True: tick the agreeing option on agreements, acknowledgements and consents (arbitration,
    # "I certify", privacy notices, AI notetakers). Each is still listed for you to read first.
    agree_to_all: bool = False


class Applicant(BaseModel):
    name: str = ""
    first_name: str = ""
    last_name: str = ""
    preferred_name: str = ""
    email: str = ""
    phone: str = ""
    location: Location = Field(default_factory=Location)
    current_company: str = ""
    linkedin_url: str = ""
    github_url: str = ""
    website_url: str = ""
    twitter_url: str = ""
    work_authorization: list[WorkAuthorization] = Field(default_factory=list)
    notice_period: str = ""       # "4 weeks"
    earliest_start: str = ""      # a date (YYYY-MM-DD) or words ("two weeks after an offer")
    salary_expectation: str = ""  # as you would write it on a form
    # How you found the job, best first; the first that matches one of a form's options is used.
    how_did_you_hear: list[str] = Field(default_factory=list)
    # Resume file to upload for each resume profile in config.yaml (by its `name`); "default" is used
    # when the job's profile has none.
    resume_files: dict[str, str] = Field(default_factory=dict)
    answers: list[CustomAnswer] = Field(default_factory=list)
    demographics: Demographics = Field(default_factory=Demographics)
    consents: Consents = Field(default_factory=Consents)

    def full_name(self) -> str:
        return self.name or " ".join(p for p in (self.first_name, self.last_name) if p)

    def first(self) -> str:
        return self.first_name or (self.full_name().split()[0] if self.full_name() else "")

    def last(self) -> str:
        if self.last_name:
            return self.last_name
        parts = self.full_name().split()
        return " ".join(parts[1:]) if len(parts) > 1 else ""

    def resume_file(self, profile_name: str) -> str:
        return self.resume_files.get(profile_name) or self.resume_files.get("default", "")


# Demographic answers belong under `demographics`, nowhere else, so a stray top-level key cannot be
# picked up by some other rule by accident.
FORBIDDEN_KEYS = re.compile(r"gender|race|ethnic|veteran|disabilit|sexual|orientation|pronoun|religio|birth", re.I)


def load_applicant(path: str | Path = DEFAULT_PATH) -> Applicant:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(
            f"{path} not found. Copy applicant.example.yaml to {path} and fill in your answers."
        )
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} should hold a mapping of keys to answers.")
    banned = [key for key in data if FORBIDDEN_KEYS.search(str(key))]
    if banned:
        raise ValueError(
            f"{path} has demographic keys at the top level ({', '.join(banned)}). Put your answers under "
            "`demographics:` instead (see applicant.example.yaml)."
        )
    try:
        return Applicant.model_validate(data)
    except ValidationError as exc:
        raise ValueError(f"{path} has a problem: {exc}") from exc
