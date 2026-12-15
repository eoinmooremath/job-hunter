"""Reading stored data for display, and keeping a draft's file and its database row in step.

The analysis JSON is read as plain JSON, not through the pydantic models, because its shape is
still changing: unknown keys are ignored and missing ones get a sensible blank.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from ..db import Database
from ..drafting import parse_file


@dataclass
class CheckLine:
    requirement: str
    required: bool | None  # None when the stored data does not say
    verdict: str
    evidence: str = ""
    note: str = ""
    claimed: str = ""
    skill: str = ""  # the skill from skills.yaml that earned the credit, when scoring by skills
    extra: dict[str, str] = field(default_factory=dict)  # other keys a newer scorer stores, shown as-is


# Keys _check reads itself; anything else on a check is shown under "extra".
READ_KEYS = {"requirement", "text", "name", "need", "verdict", "status", "result", "evidence", "resume_quote",
             "quote", "note", "notes", "reason", "claimed", "required", "kind", "importance", "priority", "level",
             "type", "skill", "skills"}


def _extra_value(value: Any) -> str:
    if isinstance(value, bool):
        return "yes" if value else ""
    if isinstance(value, Mapping):
        return ", ".join(f"{k}: {_text(v)}" for k, v in value.items() if _text(v))
    return _text(value)


@dataclass
class AnalysisView:
    summary: str = ""
    responsibilities: list[str] = None  # type: ignore[assignment]
    must_haves: list[str] = None  # type: ignore[assignment]
    nice_to_haves: list[str] = None  # type: ignore[assignment]
    checks: list[CheckLine] = None  # type: ignore[assignment]
    error: str = ""

    def __post_init__(self):
        for name in ("responsibilities", "must_haves", "nice_to_haves", "checks"):
            if getattr(self, name) is None:
                setattr(self, name, [])

    def tally(self) -> dict[str, int]:
        out = {"met": 0, "partly": 0, "missing": 0, "other": 0}
        for check in self.checks:
            out[check.verdict if check.verdict in out else "other"] += 1
        return out


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)):
        return "; ".join(_text(v) for v in value if _text(v))
    return str(value)


def _strings(value: Any) -> list[str]:
    if isinstance(value, list):
        return [_text(v) for v in value if _text(v)]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _required(item: Mapping) -> bool | None:
    if "required" in item and isinstance(item["required"], bool):
        return item["required"]
    for key in ("kind", "importance", "priority", "level", "type", "required"):
        value = item.get(key)
        if isinstance(value, str):
            text = value.lower()
            if any(word in text for word in ("pref", "nice", "bonus", "optional", "plus")):
                return False
            if any(word in text for word in ("req", "must", "essential")):
                return True
    return None


def _check(item: Any) -> CheckLine | None:
    if isinstance(item, str):
        return CheckLine(requirement=item, required=None, verdict="")
    if not isinstance(item, Mapping):
        return None
    requirement = _text(item.get("requirement") or item.get("text") or item.get("name") or item.get("need"))
    verdict = _text(item.get("verdict") or item.get("status") or item.get("result")).lower()
    evidence = item.get("evidence") or item.get("resume_quote") or item.get("quote")
    return CheckLine(
        requirement=requirement or "(no requirement text)",
        required=_required(item),
        verdict=verdict,
        evidence=_text(evidence),
        note=_text(item.get("note") or item.get("notes") or item.get("reason")),
        claimed=_text(item.get("claimed")).lower(),
        skill=_text(item.get("skill") or item.get("skills")),
        extra={key.replace("_", " "): text for key, value in item.items()
               if key not in READ_KEYS and (text := _extra_value(value))},
    )


def read_analysis(analysis_json: str | None) -> AnalysisView:
    if not analysis_json:
        return AnalysisView()
    try:
        data = json.loads(analysis_json)
    except (TypeError, ValueError) as exc:
        return AnalysisView(error=f"The stored analysis is not valid JSON ({exc}).")
    if not isinstance(data, Mapping):
        return AnalysisView(error="The stored analysis is not a JSON object.")
    raw_checks = data.get("checks") or data.get("checklist") or []
    checks = [c for c in (_check(item) for item in (raw_checks if isinstance(raw_checks, list) else [])) if c]
    return AnalysisView(
        summary=_text(data.get("summary")),
        responsibilities=_strings(data.get("responsibilities")),
        must_haves=_strings(data.get("must_haves")),
        nice_to_haves=_strings(data.get("nice_to_haves")),
        checks=checks,
    )


def read_json_list(text: str | None) -> list:
    try:
        value = json.loads(text or "[]")
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


# ---- draft files ----------------------------------------------------------------------


def draft_text(row: Mapping) -> tuple[str, str, str]:
    """The draft as the person last left it: from its file if there is one, else the database.

    Returns (subject, body, problem); `problem` explains why the stored text is shown instead.
    """
    path = Path(row["file_path"]) if row["file_path"] else None
    if path and path.is_file():
        try:
            subject, body = parse_file(path.read_text(encoding="utf-8"))
            return subject, body, ""
        except ValueError as exc:
            return row["subject"], row["body"], f"The draft file could not be read ({exc}); showing the stored text."
    return row["subject"], row["body"], ""


def file_fingerprint(row: Mapping) -> str:
    """A short hash of the draft file as it is now, or "" if there is none.

    The review page sends it back with an edit, so an edit made in an editor after the page was
    opened is noticed instead of overwritten.
    """
    path = Path(row["file_path"]) if row["file_path"] else None
    if not path or not path.is_file():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


class FileChanged(ValueError):
    """The draft file was edited on disk after the page showing it was opened."""


def clean_edit(subject: str, body: str) -> tuple[str, str]:
    """Tidy text from the form and refuse what the draft file could not hold."""
    subject = " ".join((subject or "").split())
    body = (body or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not subject:
        raise ValueError("The subject is empty.")
    if not body:
        raise ValueError("The body is empty.")
    if any(line.startswith("#") for line in body.split("\n")):
        raise ValueError("A body line starts with #. Lines starting with # are notes in the draft file and "
                         "would be dropped; reword that line.")
    return subject, body


def save_draft(db: Database, row: Mapping, subject: str, body: str, expected: str = "") -> tuple[str, str]:
    """Write edited text to the draft file (keeping its # notes) and to the database.

    After this, drafting.approve reads back exactly this text from the file. With `expected`
    (file_fingerprint as the page saw it), a file changed on disk since then is left alone and
    FileChanged is raised.
    """
    if row["status"] != "draft":
        raise ValueError(f"Email {row['id']} is {row['status']}; only drafts can be edited.")
    if expected and file_fingerprint(row) not in ("", expected):
        raise FileChanged(f"the draft file was edited on disk after this page was opened, so it was left as "
                          f"it is. Your browser edits were not saved: go back to copy them, reload, and apply "
                          f"them again.")
    subject, body = clean_edit(subject, body)
    if row["file_path"]:
        path = Path(row["file_path"])
        notes: list[str] = []
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.startswith("#"):
                    break
                notes.append(line)
        if not notes:
            notes = [f"# Draft {row['id']}", "# Lines starting with # are notes for you and are never sent."]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(notes) + f"\n\nSubject: {subject}\n\n{body}\n", encoding="utf-8")
        if parse_file(path.read_text(encoding="utf-8")) != (subject, body):
            raise ValueError("The draft file did not read back as written.")
    db.update_email_text(row["id"], subject, body)
    return subject, body
