"""Application packets: the proposed answers for one job's form, held for the user to check.

`build_packet` reads the job's form from its board, fills it (fill.py) and stores the result twice,
like the email drafts: a row in the `applications` table and a file in data/applications/ that
the user can read and edit. Approving a packet marks it ready for the user to submit by hand on
the real form. Nothing here, or anywhere in the program, submits an application.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Callable, Mapping

import httpx
import yaml
from pydantic import BaseModel, Field

from ..config import Config
from ..db import Database
from ..sources.ats import fetch_board
from . import ashby, greenhouse, lever
from .fill import SOURCE_LABELS, Answer, AnswerWriter, Filler, fill_form
from .forms import ApplicationForm, FormError, posting_from_sighting, posting_from_url
from .profile import Applicant

FORM_FETCHERS = {"ashby": ashby.fetch_form, "greenhouse": greenhouse.fetch_form, "lever": lever.fetch_form}


class Packet(BaseModel):
    job_id: int
    company: str
    job_title: str
    ats: str
    posting_url: str = ""
    apply_url: str = ""
    form_source: str = ""
    resume_profile: str = ""
    resume_file: str = ""
    model: str = ""
    notes: list[str] = Field(default_factory=list)      # about the form
    warnings: list[str] = Field(default_factory=list)   # about the packet as a whole
    answers: list[Answer] = Field(default_factory=list)

    def needs_you(self) -> list[Answer]:
        return [a for a in self.answers if a.needs_you]

    def all_warnings(self) -> list[str]:
        out = list(self.warnings)
        for answer in self.answers:
            out += [f"{answer.field.label}: {w}" for w in answer.warnings]
        return out

    def counts(self) -> dict[str, int]:
        tally = {source: 0 for source in SOURCE_LABELS}
        for answer in self.answers:
            tally[answer.source] += 1
        return tally


class NeedsCheck(Exception):
    """The packet has warnings or fields left for the user, and was approved without saying they were checked."""

    def __init__(self, warnings: list[str], needs_you: list[str]):
        super().__init__("packet has points to check")
        self.warnings = warnings
        self.needs_you = needs_you


class FileChanged(ValueError):
    """The packet file was edited on disk after the page showing it was opened."""


def applications_dir(config: Config) -> Path:
    return Path(config.database).parent / "applications"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:30] or "x"


# ---- finding a job's form ---------------------------------------------------------------------


def locate_posting(db: Database, job: Mapping) -> tuple[str, str, str] | None:
    """(ats, slug, posting id) for a job, from where it was seen or from its links."""
    for sighting in db.sightings(job["id"]):
        found = posting_from_sighting(sighting["source"], sighting["source_id"])
        if found:
            return found
    for url in (job["apply_url"], job["url"]):
        found = posting_from_url(url or "")
        if found:
            return found
    return None


def add_job_from_url(db: Database, client: httpx.Client, url: str) -> int:
    """Store the posting at an Ashby, Greenhouse or Lever URL (from its board's feed) and return its job id."""
    found = posting_from_url(url)
    if not found:
        raise FormError(f"{url} is not an Ashby, Greenhouse or Lever posting link.")
    ats, slug, posting_id = found
    row = db.conn.execute("SELECT job_id FROM job_sightings WHERE source = ? AND source_id = ?",
                          (ats, f"{slug}:{posting_id}")).fetchone()
    if row:
        return row["job_id"]
    for posting in fetch_board(client, ats, slug):
        if posting.source_id.lower() == f"{slug}:{posting_id}".lower():
            job_id, _ = db.upsert_job(posting)
            return job_id
    raise FormError(f"The {slug} board on {ats} does not list posting {posting_id} (closed or unlisted).")


# ---- building ------------------------------------------------------------------------------------


def build_packet(db: Database, config: Config, applicant: Applicant, job_id: int, client: httpx.Client,
                 writer: AnswerWriter | None = None, rebuild: bool = False,
                 form: ApplicationForm | None = None, log: Callable[[str], None] = print) -> tuple[int, Packet]:
    """Read the job's form, fill it and store the packet. Returns (application id, packet).

    `form` (tests) skips fetching. A job has one live packet: `rebuild` replaces a draft, and an
    approved or submitted packet is never replaced.
    """
    job = db.job(job_id)
    if job is None:
        raise ValueError(f"no job with id {job_id}")
    existing = db.live_application_for_job(job_id)
    if existing is not None and not rebuild:
        raise ValueError(f"job {job_id} already has application packet {existing['id']} ({existing['status']}); "
                         "use --rebuild to replace a draft")
    if existing is not None and existing["status"] != "draft":
        raise ValueError(f"packet {existing['id']} is {existing['status']}; reject it first to build a new one")
    if form is None:
        found = locate_posting(db, job)
        if found is None:
            raise FormError(f"job {job_id} is not on Ashby, Greenhouse or Lever, so its form cannot be read "
                            "(other boards are not supported yet).")
        ats, slug, posting_id = found
        log(f"  reading the {ats} form for {job['company']}: {job['title']}")
        form = FORM_FETCHERS[ats](client, slug, posting_id)
    profile = config.resume_named(db.analysis_resume(job_id)) or config.pick_resume(job["title"])
    resume = profile.read()
    filler = Filler(applicant, job, resume, profile.name, writer)
    answers = fill_form(form.fields, filler)
    packet = Packet(
        job_id=job_id, company=job["company"], job_title=job["title"], ats=form.ats,
        posting_url=form.posting_url or job["url"], apply_url=form.apply_url or job["apply_url"],
        form_source=form.source_url, resume_profile=profile.name, resume_file=applicant.resume_file(profile.name),
        model=writer.model if writer and writer.calls else "", notes=form.notes, answers=answers,
    )
    if not resume:
        packet.warnings.append(f"Resume file {profile.path} is missing or empty, so no free-text answer was drafted.")
    if packet.resume_file and not Path(packet.resume_file).is_file():
        packet.warnings.append(f"The resume file to upload, {packet.resume_file}, does not exist.")
    data = packet.model_dump_json()
    if existing is not None:
        app_id = existing["id"]
        db.replace_application(app_id, packet.posting_url, packet.apply_url, profile.name, packet.resume_file,
                               packet.model, data)
    else:
        app_id = db.add_application(job_id, form.ats, packet.posting_url, packet.apply_url, profile.name,
                                    packet.resume_file, packet.model, data)
    folder = applications_dir(config)
    folder.mkdir(parents=True, exist_ok=True)
    path = Path(existing["file_path"]) if existing is not None and existing["file_path"] else \
        folder / f"{app_id:04d}-{_slug(job['company'])}-{_slug(job['title'])}.yaml"
    path.write_text(render_file(app_id, packet), encoding="utf-8")
    db.set_application_file(app_id, str(path))
    if writer is not None:
        for _ in range(writer.calls):
            db.log_usage("model", "draft_application_answer", job_id=job_id)
    return app_id, packet


# ---- the packet file: what the person reads and edits ---------------------------------------------


def _field_entry(answer: Answer) -> dict:
    field = answer.field
    entry: dict = {"label": field.label, "key": field.key, "type": field.kind, "required": field.required,
                   "source": answer.source, "answer": answer.value}
    if field.options:
        entry["options"] = [o.label for o in field.options]
    if answer.needs_you:
        entry["needs_you"] = True
    if answer.reserved:
        entry["left_for_you_on_the_form"] = answer.reserved
    if answer.note:
        entry["note"] = answer.note
    if answer.warnings:
        entry["warnings"] = answer.warnings
    if answer.evidence:
        entry["evidence"] = answer.evidence
    return entry


def render_file(app_id: int, packet: Packet, status: str = "draft") -> str:
    needs = packet.needs_you()
    lines = [
        f"# Application packet {app_id}: {packet.company}, {packet.job_title}",
        "# NOTHING HERE IS SUBMITTED. Approving only marks this ready for you to submit by hand at:",
        f"#   {packet.apply_url}",
        "# Edit the `answer:` lines (and resume_to_attach) here or on the dashboard, then:",
        f"#   job-hunter approve-application {app_id}",
        "# Lines starting with # and every other key are rewritten from the packet; only answers are read back.",
    ]
    warnings = packet.all_warnings()
    if warnings:
        lines += ["#", "# CHECK BEFORE APPROVING:"] + [f"#   - {w}" for w in warnings]
    if needs:
        lines += ["#", f"# LEFT FOR YOU ({len(needs)}): answer these on the real form yourself:"]
        lines += [f"#   - {a.field.label}" + (" (required)" if a.field.required else "") for a in needs]
    for note in packet.notes:
        lines.append(f"# Note: {note}")
    body = {
        "application": app_id,
        "status": status,
        "company": packet.company,
        "role": packet.job_title,
        "submit_by_hand_at": packet.apply_url,
        "resume_profile": packet.resume_profile,
        "resume_to_attach": packet.resume_file,
        "fields": [_field_entry(a) for a in packet.answers],
    }
    text = yaml.safe_dump(body, sort_keys=False, allow_unicode=True, width=100)
    return "\n".join(lines) + "\n\n" + text


def parse_file(text: str) -> tuple[dict[str, object], str | None]:
    """The answers (by field key) and the resume file from a packet file."""
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"the packet file is not valid YAML: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("fields"), list):
        raise ValueError("the packet file has no `fields` list")
    answers = {}
    for entry in data["fields"]:
        if isinstance(entry, dict) and "key" in entry:
            answers[str(entry["key"])] = entry.get("answer", "")
    resume = data.get("resume_to_attach")
    return answers, (str(resume) if resume is not None else None)


# ---- edits, approval -------------------------------------------------------------------------------


def _as_list(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [p.strip() for p in re.split(r"[\n;]", str(value or "")) if p.strip()]


def checked_value(answer: Answer, value: object) -> str | list[str]:
    """A new value for a field, fitted to its kind; ValueError if it cannot be one of the options."""
    field = answer.field
    if value is None:
        value = ""
    if isinstance(value, bool):
        value = "Yes" if value else "No"
    if field.kind == "multi_select":
        chosen = _as_list(value)
        labels = {o.label.lower(): o.label for o in field.options}
        bad = [c for c in chosen if labels and c.lower() not in labels]
        if bad:
            raise ValueError(f'"{field.label}": "{bad[0]}" is not one of the options.')
        return [labels.get(c.lower(), c) for c in chosen]
    text = str(value).replace("\r\n", "\n").strip()
    if not text:
        return ""
    if field.kind == "boolean" and not field.options:
        mapped = {"yes": "Yes", "true": "Yes", "no": "No", "false": "No"}.get(text.lower())
        if mapped is None:
            raise ValueError(f'"{field.label}" takes Yes or No, not "{text}".')
        return mapped
    if field.kind in ("select", "boolean") and field.options:
        labels = {o.label.lower(): o.label for o in field.options}
        if text.lower() not in labels:
            raise ValueError(f'"{field.label}": "{text}" is not one of the options.')
        return labels[text.lower()]
    return text


def _same(a: object, b: object) -> bool:
    a, b = ({True: "Yes", False: "No"}[v] if isinstance(v, bool) else v for v in (a, b))
    if a is None:
        a = ""
    if b is None:
        b = ""
    if isinstance(a, list) or isinstance(b, list):
        return _as_list(a) == _as_list(b)
    return str(a or "").strip() == str(b or "").strip()


def apply_edits(packet: Packet, edits: Mapping[str, object], resume_file: str | None = None) -> int:
    """Put the user's answers into the packet. Returns how many fields changed."""
    changed = 0
    for answer in packet.answers:
        if answer.reserved or answer.field.key not in edits or _same(edits[answer.field.key], answer.value):
            continue
        answer.value = checked_value(answer, edits[answer.field.key])
        changed += 1
        if answer.is_blank():
            answer.source = "blank"
            answer.needs_you = answer.field.required or answer.field.voluntary
            answer.note = "Cleared by you."
        else:
            answer.source = "you"
            answer.needs_you = False
            answer.note = "Edited by you."
            answer.warnings = []
            answer.evidence = []
    if resume_file is not None and resume_file.strip() != packet.resume_file:
        packet.resume_file = resume_file.strip()
        packet.warnings = [w for w in packet.warnings if "resume file to upload" not in w]
        if packet.resume_file and not Path(packet.resume_file).is_file():
            packet.warnings.append(f"The resume file to upload, {packet.resume_file}, does not exist.")
        changed += 1
    return changed


def load_packet(row: Mapping) -> Packet:
    return Packet.model_validate_json(row["packet_json"])


def file_fingerprint(row: Mapping) -> str:
    from ..web.readers import file_fingerprint as fingerprint

    return fingerprint(row)


def save_packet(db: Database, row: Mapping, packet: Packet, expected: str = "") -> None:
    """Write a draft packet to its file and the database together."""
    if row["status"] != "draft":
        raise ValueError(f"packet {row['id']} is {row['status']}; only drafts can be edited")
    if expected and file_fingerprint(row) not in ("", expected):
        raise FileChanged("the packet file was edited on disk after this page was opened, so it was left as it "
                          "is. Your browser edits were not saved: reload and apply them again.")
    db.update_application_packet(row["id"], packet.model_dump_json(), packet.resume_file)
    if row["file_path"]:
        path = Path(row["file_path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_file(row["id"], packet), encoding="utf-8")


def packet_with_file_edits(row: Mapping) -> Packet:
    """The stored packet with any answers edited in its file applied."""
    packet = load_packet(row)
    path = Path(row["file_path"]) if row["file_path"] else None
    if path and path.is_file():
        edits, resume = parse_file(path.read_text(encoding="utf-8"))
        apply_edits(packet, edits, resume)
    return packet


def approve(db: Database, app_id: int, checked: bool = False) -> Packet:
    """Mark a packet ready for the user to submit by hand, taking answers from its file so edits count.

    Raises NeedsCheck when the packet has warnings or fields left for the user and `checked` is not
    set: approving past them has to be deliberate. Submits nothing.
    """
    row = db.application(app_id)
    if row is None:
        raise ValueError(f"no application packet with id {app_id}")
    if row["status"] != "draft":
        raise ValueError(f"packet {app_id} is already {row['status']}")
    packet = packet_with_file_edits(row)
    warnings = packet.all_warnings()
    needs = [a.field.label for a in packet.needs_you()]
    if (warnings or needs) and not checked:
        save_packet(db, row, packet)
        raise NeedsCheck(warnings, needs)
    save_packet(db, row, packet)
    db.decide_application(app_id, "approved")
    if row["file_path"]:
        Path(row["file_path"]).write_text(render_file(app_id, packet, status="approved"), encoding="utf-8")
    return packet


def reject(db: Database, app_id: int) -> None:
    row = db.application(app_id)
    if row is None:
        raise ValueError(f"no application packet with id {app_id}")
    if row["status"] not in ("draft", "approved"):
        raise ValueError(f"packet {app_id} is already {row['status']}")
    db.decide_application(app_id, "rejected")


def unapprove(db: Database, app_id: int) -> None:
    row = db.application(app_id)
    if row is None or row["status"] != "approved":
        raise ValueError(f"packet {app_id} is not approved")
    db.decide_application(app_id, "draft")


def mark_submitted(db: Database, app_id: int) -> None:
    """Record that the user submitted the application themselves. The program never does."""
    row = db.application(app_id)
    if row is None:
        raise ValueError(f"no application packet with id {app_id}")
    if row["status"] != "approved":
        raise ValueError(f"packet {app_id} is {row['status']}; approve it before marking it submitted")
    db.decide_application(app_id, "submitted")


def packet_summary(packet: Packet) -> str:
    c = packet.counts()
    return (f"{len(packet.answers)} fields: {c['profile']} from your profile, {c['rule']} by rule, "
            f"{c['model']} drafted by the model, {len(packet.needs_you())} left for you")


def dumps(packet: Packet) -> str:
    return json.dumps(json.loads(packet.model_dump_json()), indent=2)
