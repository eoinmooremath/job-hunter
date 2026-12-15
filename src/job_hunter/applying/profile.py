"""The applicant profile: standard answers the user writes once, in data/applicant.yaml.

Every answer the filler gives without the model comes from this file. It holds no demographic
answers (gender, race, veteran status, disability) and none are read from it: those questions are
always left for the user.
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
    """An answer the user wrote for a kind of question, chosen when the label contains any of `match`."""

    match: list[str]
    answer: str
    note: str = ""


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


# Keys that must never appear: the filler does not answer these questions, so the file should not
# hold them either.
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
            f"{path} has demographic keys ({', '.join(banned)}). Remove them: those questions are always "
            "left for you to answer on the form."
        )
    try:
        return Applicant.model_validate(data)
    except ValidationError as exc:
        raise ValueError(f"{path} has a problem: {exc}") from exc
