"""The user's skills list (data/skills.yaml): their own levels and years, set once by hand.

Scoring against this list keeps the model from deciding how strong the user is. The model only
says which skills a requirement is about; the level, the years and the areas a skill may count
toward all come from this file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from .models import Area

Level = Literal["expert", "core", "working", "exposure"]
LEVEL_RANK = {"exposure": 0, "working": 1, "core": 2, "expert": 3}


class Skill(BaseModel):
    id: str
    name: str
    level: Level
    years: float = 0
    areas: list[Area] = Field(default_factory=list)
    evidence: str = ""


def load_skills(path: str | Path) -> list[Skill]:
    """The skills in `path`, or an empty list if the file does not exist."""
    path = Path(path)
    if not path.is_file():
        return []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    skills = [Skill.model_validate(item) for item in data.get("skills") or []]
    ids = [s.id for s in skills]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"{path}: skill ids must be unique; repeated: {', '.join(duplicates)}")
    return skills


def describe(skills: list[Skill]) -> str:
    """The list as the model sees it: ids, names and areas, but not levels or years."""
    return "\n".join(f"{s.id}: {s.name} [areas: {', '.join(s.areas)}]" for s in skills)
