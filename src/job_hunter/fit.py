"""Fit scoring: the model judges one requirement at a time, the code checks its evidence and does the sums.

A model asked for a single 0-100 number tends to be generous and cannot be audited. Here it
only says, per requirement, which resume passage shows it and whether that meets it. The code
then confirms the passage really is in the resume (a claim without one counts as missing),
keeps the resume's own wording of it, and computes the score from the tally.
"""

from __future__ import annotations

import re

from .models import FitJudgements, PostingFacts, RequirementCheck, SkillMatches
from .skills import LEVEL_RANK, Skill, evidence_for
from .text import find_passage, plain_words

MUST_WEIGHT = 3  # a required item counts three times as much as a preferred one
NICE_WEIGHT = 1
CREDIT = {"met": 1.0, "partly": 0.4, "missing": 0.0}
# A required item asking for at least twice your years usually decides the application on its
# own, however well the rest matches, so it caps the score.
TOO_FEW_YEARS_CAP = 40


def requirements(facts: PostingFacts) -> list[tuple[str, bool]]:
    """Every requirement once, required ones first, as (text, required)."""
    seen: set[str] = set()
    items = []
    for required, texts in ((True, facts.must_haves), (False, facts.nice_to_haves)):
        for text in texts:
            key = plain_words(text)
            if key and key not in seen:
                seen.add(key)
                items.append((" ".join(text.split()), required))
    return items


def check_requirements(facts: PostingFacts, answer: FitJudgements, resume: str) -> list[RequirementCheck]:
    """Turn the model's judgements into checks that hold up against the resume.

    A requirement the model skipped is missing. So is one it called met or partly without a
    passage that appears word for word in the resume (see text.find_passage). The evidence kept
    is the resume's wording, not the model's copy of it.
    """
    items = requirements(facts)
    by_text = {plain_words(text): index for index, (text, _) in enumerate(items)}
    checks = [
        RequirementCheck(requirement=text, required=required, verdict="missing",
                         note="The model gave no answer for this one.")
        for text, required in items
    ]
    answered: set[int] = set()
    for judgement in answer.judgements:
        # The copied text is a safer pointer than the number, which small models miscount.
        index = by_text.get(plain_words(judgement.requirement), judgement.number - 1)
        if not 0 <= index < len(items) or index in answered:
            continue
        answered.add(index)
        check = checks[index]
        check.claimed, check.note = judgement.verdict, ""
        if judgement.verdict == "missing":
            continue
        quote = " ".join(judgement.evidence.split())
        passage = find_passage(quote, resume)
        if not plain_words(quote):
            check.note = f"The model called this {judgement.verdict} but quoted nothing from the resume."
        elif not passage:
            check.note = f'The model called this {judgement.verdict}, but its quote is not in the resume: "{quote}"'
        else:
            check.verdict, check.evidence = judgement.verdict, passage
    return checks


LEVEL_VERDICT = {"expert": "met", "core": "met", "working": "partly", "exposure": "missing"}
_YEARS = re.compile(r"(\d+(?:\.\d+)?)\s*\+?\s*(?:or more\s+|plus\s+)?(?:years?|yrs?)\b", re.I)


def years_asked(requirement: str) -> float:
    """The years of experience a requirement asks for, read from its own words; 0 if none.

    "3-5 years" asks for 3. The code reads this, not the model, so it cannot be misread kindly.
    """
    ranges = re.search(r"(\d+(?:\.\d+)?)\s*(?:-|–|to)\s*\d+(?:\.\d+)?\s*\+?\s*(?:years?|yrs?)\b", requirement, re.I)
    if ranges:
        return float(ranges.group(1))
    found = _YEARS.search(requirement)
    return float(found.group(1)) if found else 0.0


def _years_text(years: float) -> str:
    return f"{years:g} year" + ("" if years == 1 else "s")


NOT_ON_RESUME = "Your skills list has this, but the resume used for this job does not show it."


def check_with_skills(facts: PostingFacts, answer: SkillMatches, skills: list[Skill],
                      resume: str = "") -> list[RequirementCheck]:
    """Score each requirement from the user's own skills list.

    The model only names the skills a requirement is about and the requirement's area. The
    code keeps a skill only if it is listed for that area (so teaching never counts toward
    software engineering), takes the strongest one, turns its level into a verdict, and caps
    the verdict when the requirement asks for more years than the list shows.

    The evidence is the skill's first linked line found in `resume` (the version used for this
    job), in that resume's words. When the resume shows none of them the credit stands, since
    the list is about the person, but the check says so.
    """
    by_id = {s.id: s for s in skills}
    items = requirements(facts)
    by_text = {plain_words(text): index for index, (text, _) in enumerate(items)}
    checks = [
        RequirementCheck(requirement=text, required=required, verdict="missing",
                         note="The model gave no answer for this one.")
        for text, required in items
    ]
    answered: set[int] = set()
    for match in answer.matches:
        index = by_text.get(plain_words(match.requirement), match.number - 1)
        if not 0 <= index < len(items) or index in answered:
            continue
        answered.add(index)
        check = checks[index]
        check.note = ""
        named = [by_id[i] for i in dict.fromkeys(match.skill_ids) if i in by_id]
        if not named:
            check.claimed = "missing"
            continue
        strongest = lambda group: max(group, key=lambda s: (LEVEL_RANK[s.level], s.years))
        check.claimed = LEVEL_VERDICT[strongest(named).level]
        usable = [s for s in named if match.area in s.areas]
        if not usable:
            names = ", ".join(s.id for s in named)
            check.note = f"Matched to {names}, which your skills list does not count toward {match.area} requirements."
            continue
        best = strongest(usable)
        verdict = LEVEL_VERDICT[best.level]
        check.skill = best.id
        on_resume = evidence_for(best, resume) if resume else ""
        check.evidence = on_resume or best.evidence
        if verdict == "missing":
            check.note = f"{best.name}: listed as exposure only."
            continue
        asked = years_asked(check.requirement)
        have = max(s.years for s in usable)
        if asked and have < asked / 2:
            check.note = f"Asks for {_years_text(asked)}; your list shows {_years_text(have)}."
            check.too_few_years = True
            continue
        if asked and have < asked and verdict == "met":
            verdict = "partly"
            check.note = f"Asks for {_years_text(asked)}; your list shows {_years_text(have)}."
        if match.closeness != "same" and verdict == "met":
            verdict = "partly"
            check.note = " ".join(filter(None, [check.note, f"{best.name} is related, not the same thing."]))
        if resume and not on_resume:
            check.note = " ".join(filter(None, [check.note, NOT_ON_RESUME]))
        check.verdict = verdict
    return checks


def fit_score(checks: list[RequirementCheck]) -> int | None:
    """0 to 100 from the tally, or None when there is nothing to count."""
    total = sum(MUST_WEIGHT if c.required else NICE_WEIGHT for c in checks)
    if not total:
        return None
    earned = sum((MUST_WEIGHT if c.required else NICE_WEIGHT) * CREDIT[c.verdict] for c in checks)
    score = int(100 * earned / total + 0.5)
    if any(c.required and c.too_few_years for c in checks):
        score = min(score, TOO_FEW_YEARS_CAP)
    return score


def thrown_out(checks: list[RequirementCheck]) -> int:
    """How many of the model's met or partly claims the code overruled to missing."""
    return sum(c.claimed in ("met", "partly") and c.verdict == "missing" for c in checks)


def tally(checks: list[RequirementCheck]) -> str:
    """One line such as "5 of 7 required met, 1 partly; 2 of 4 preferred met"."""
    parts = []
    for required, label in ((True, "required"), (False, "preferred")):
        group = [c for c in checks if c.required == required]
        if not group:
            continue
        met = sum(c.verdict == "met" for c in group)
        partly = sum(c.verdict == "partly" for c in group)
        parts.append(f"{met} of {len(group)} {label} met" + (f", {partly} partly" if partly else ""))
    return "; ".join(parts)
