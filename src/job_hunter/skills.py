"""The user's skills list (data/skills.yaml): their own levels and years, set once by hand.

Scoring against this list keeps the model from deciding how strong the user is. The model only
says which skills a requirement is about; the level, the years and the areas a skill may count
toward all come from this file.

Each skill links to the lines of the user's resumes that show it. The links are checked word for
word against the resume files (`job-hunter skills`), so the list cannot drift from what the
resumes say, and the line on the resume actually sent for a job is the evidence shown for it.
`part_of` records overlap: a skill whose years are already counted inside another's.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

from .models import Area
from .text import find_passage

Level = Literal["expert", "core", "working", "exposure"]
LEVEL_RANK = {"exposure": 0, "working": 1, "core": 2, "expert": 3}


class Link(BaseModel):
    """One resume line that shows a skill."""

    quote: str  # copied from a resume; checked word for word against the resume files
    what: str = ""  # the role or project it comes from, with its dates
    years: float | None = None  # this piece's own years, when the skill draws on several


class Skill(BaseModel):
    id: str
    name: str
    level: Level
    years: float = 0  # the total; a part_of skill's years are already inside its parent's
    areas: list[Area] = Field(default_factory=list)
    evidence: str = ""  # one resume line: the original single form, kept alongside links
    part_of: str = ""  # id of the skill whose years already include this one's
    note: str = ""  # how the years were counted, and what overlaps what
    links: list[Link] = Field(default_factory=list)

    @model_validator(mode="after")
    def _evidence_and_links(self):
        """A skill with only `evidence` gets it as its one link; one with only links gets the first as evidence."""
        if self.evidence and not self.links:
            self.links = [Link(quote=self.evidence)]
        elif self.links and not self.evidence:
            self.evidence = self.links[0].quote
        return self

    def lines(self) -> list[str]:
        """Every resume line this skill points to: its links, then `evidence` if it is not one of them."""
        quotes = [link.quote for link in self.links]
        return quotes + ([self.evidence] if self.evidence and self.evidence not in quotes else [])


def _read_yaml(path: Path) -> dict:
    if not path.is_file():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def load_skills(path: str | Path) -> list[Skill]:
    """The skills in `path`, or an empty list if the file does not exist."""
    path = Path(path)
    skills = [Skill.model_validate(item) for item in _read_yaml(path).get("skills") or []]
    ids = [s.id for s in skills]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"{path}: skill ids must be unique; repeated: {', '.join(duplicates)}")
    by_id = {s.id: s for s in skills}
    for skill in skills:
        if skill.part_of and skill.part_of not in by_id:
            raise ValueError(f"{path}: {skill.id} is part_of {skill.part_of}, which is not in the list")
        seen, current = {skill.id}, skill
        while current.part_of:
            current = by_id[current.part_of]
            if current.id in seen:
                raise ValueError(f"{path}: part_of goes round in a circle at {skill.id}")
            seen.add(current.id)
    return skills


def load_sources(path: str | Path, fallback: dict[str, str] | None = None) -> dict[str, str]:
    """The resumes the links quote, as {short name: file path}, from the file's `sources:`.

    Without a `sources:` section, `fallback` (the resumes in config.yaml) is used.
    """
    sources = _read_yaml(Path(path)).get("sources") or {}
    return {str(name): str(file) for name, file in sources.items()} or dict(fallback or {})


def read_source(path: str | Path) -> str:
    """A resume file as plain text: HTML is reduced to its words, Markdown is kept as it is."""
    path = Path(path)
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in (".html", ".htm"):
        text = re.sub(r"(?is)<(style|script|head)\b.*?</\1>", " ", text)
        text = re.sub(r"(?s)<[^>]+>", " ", text)
        text = html.unescape(text)
    return text


def evidence_for(skill: Skill, resume: str) -> str:
    """The first of the skill's lines that appears in `resume`, in the resume's own words; "" if none."""
    for quote in skill.lines():
        passage = find_passage(quote, resume)
        if passage:
            return passage
    return ""


@dataclass
class LinkReport:
    """Where each link was found, and what is wrong with the list."""

    found: dict[tuple[str, int], list[str]] = field(default_factory=dict)  # (skill id, link index) -> sources
    problems: list[str] = field(default_factory=list)


def check_links(skills: list[Skill], sources: dict[str, str]) -> LinkReport:
    """Look for every link in every resume, and check that the years are consistent."""
    report = LinkReport()
    texts = {}
    for name, file in sources.items():
        texts[name] = read_source(file)
        if not texts[name]:
            report.problems.append(f"resume '{name}' not found at {file}")
    by_id = {s.id: s for s in skills}
    for skill in skills:
        if not skill.links:
            report.problems.append(f"{skill.id}: no resume line linked")
        for index, link in enumerate(skill.links):
            where = [name for name, text in texts.items() if text and find_passage(link.quote, text)]
            report.found[(skill.id, index)] = where
            if not where:
                report.problems.append(f'{skill.id}: not in any resume: "{link.quote}"')
            if link.years is not None and link.years > skill.years:
                report.problems.append(f"{skill.id}: a link claims {link.years:g} years, more than the "
                                       f"skill's total of {skill.years:g}")
        if skill.evidence not in [link.quote for link in skill.links]:
            if not any(text and find_passage(skill.evidence, text) for text in texts.values()):
                report.problems.append(f'{skill.id}: evidence not in any resume: "{skill.evidence}"')
        parent = by_id.get(skill.part_of)
        if parent and skill.years > parent.years:
            report.problems.append(f"{skill.id} ({skill.years:g} years) is part_of {parent.id}, "
                                   f"which has only {parent.years:g}")
    return report


def describe(skills: list[Skill]) -> str:
    """The list as the model sees it: ids, names and areas, but not levels or years."""
    return "\n".join(f"{s.id}: {s.name} [areas: {', '.join(s.areas)}]" for s in skills)
