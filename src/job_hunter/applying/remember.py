"""Save answers the user typed into a real form back to data/applicant.yaml, so the next packet fills them.

Only answers the user gave themselves, and only when they ask (the "Remember" button on the fill
panel). Voluntary questions (gender, race, veteran status, disability, pronouns, ...) go under
`demographics`; any other question becomes an `answers` entry matched on its label. The file is
edited in place, so its comments survive, and is checked by loading it again: if that fails the
original text is put back.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .fill import DEMOGRAPHIC, demographic_topic
from .forms import FormField
from .profile import load_applicant


@dataclass
class Given:
    """One answer the user gave on the form."""
    field: FormField
    value: str


def _q(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)  # a JSON string is a valid double-quoted YAML scalar


def _block(lines: list[str], key: str) -> tuple[int, int] | None:
    """The line range of a top-level `key:` block: its own line through its last indented line."""
    start = next((i for i, line in enumerate(lines) if re.match(rf"^{re.escape(key)}:(\s|$)", line)), None)
    if start is None:
        return None
    end = start + 1
    while end < len(lines) and (lines[end].startswith((" ", "\t", "-")) or not lines[end].strip()):
        end += 1
    while end > start + 1 and not lines[end - 1].strip():  # leave blank lines after the block alone
        end -= 1
    return start, end


def is_voluntary(field: FormField) -> bool:
    return field.voluntary or bool(DEMOGRAPHIC.search(field.label))


def remember(path: str | Path, given: list[Given]) -> list[str]:
    """Write the answers into the applicant file. Returns one line per answer saved."""
    path = Path(path)
    original = path.read_text(encoding="utf-8")
    me = load_applicant(path)
    demographics: dict[str, str] = {}
    answers = [a.model_dump(exclude_defaults=True) for a in me.answers]
    saved = []
    for item in given:
        value = item.value.strip()
        if not value:
            continue
        if is_voluntary(item.field):
            topic = demographic_topic(item.field)
            if not topic:
                continue
            demographics[topic] = value
            saved.append(f"{item.field.label}: {value} (demographics: {topic})")
            continue
        label = re.sub(r"\s+", " ", item.field.label).strip()
        answers = [a for a in answers if a.get("match") != [label]]
        answers.append({"match": [label], "answer": value, "exact": True})
        saved.append(f"{label}: {value}")
    if not saved:
        return []

    lines = original.splitlines()
    if demographics:
        span = _block(lines, "demographics")
        if span is None:
            lines += ["", "demographics:"]
            span = (len(lines) - 1, len(lines))
        start, end = span
        body = lines[start + 1:end]
        for topic, value in demographics.items():
            at = next((i for i, line in enumerate(body) if re.match(rf"^\s+{topic}:", line)), None)
            if at is None:
                body.append(f"  {topic}: {_q(value)}")
            else:
                body[at] = f"  {topic}: {_q(value)}"
        lines[start:end] = [lines[start].split(":")[0] + ":", *body]
    if answers != [a.model_dump(exclude_defaults=True) for a in me.answers]:
        rendered = ["answers:"]
        for a in answers:
            rendered.append(f"  - match: [{', '.join(_q(m) for m in a['match'])}]")
            rendered.append(f"    answer: {_q(a['answer'])}")
            if a.get("note"):
                rendered.append(f"    note: {_q(a['note'])}")
            if a.get("exact"):
                rendered.append("    exact: true")
        span = _block(lines, "answers")
        if span is None:
            lines += ["", *rendered]
        else:
            lines[span[0]:span[1]] = rendered
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        load_applicant(path)
    except Exception:
        path.write_text(original, encoding="utf-8")
        raise
    return saved
