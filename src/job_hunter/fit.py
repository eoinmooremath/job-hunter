"""Fit scoring: the model judges one requirement at a time, the code checks its evidence and does the sums.

A model asked for a single 0-100 number tends to be generous and cannot be audited. Here it
only says, per requirement, which resume passage shows it and whether that meets it. The code
then confirms the passage really is in the resume (a claim without one counts as missing),
keeps the resume's own wording of it, and computes the score from the tally.
"""

from __future__ import annotations

from .models import FitJudgements, PostingFacts, RequirementCheck
from .text import find_passage, plain_words

MUST_WEIGHT = 3  # a required item counts three times as much as a preferred one
NICE_WEIGHT = 1
CREDIT = {"met": 1.0, "partly": 0.5, "missing": 0.0}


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


def fit_score(checks: list[RequirementCheck]) -> int | None:
    """0 to 100 from the tally, or None when there is nothing to count."""
    total = sum(MUST_WEIGHT if c.required else NICE_WEIGHT for c in checks)
    if not total:
        return None
    earned = sum((MUST_WEIGHT if c.required else NICE_WEIGHT) * CREDIT[c.verdict] for c in checks)
    return int(100 * earned / total + 0.5)


def thrown_out(checks: list[RequirementCheck]) -> int:
    """How many of the model's met or partly claims had no real resume passage behind them."""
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
