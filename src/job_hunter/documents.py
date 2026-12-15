"""Resumes and cover letters to attach to outreach emails.

- The resumes listed in config.yaml (`resumes`, or `resume_path`) are the starting points. Each
  email suggests the one it was written from. If a PDF sits next to a resume's Markdown file
  (data/resumes/ai_engineer.md and data/resumes/ai_engineer.pdf), that PDF is what gets attached;
  otherwise the Markdown is rendered to a PDF.
- New versions are written in the dashboard's Markdown editor and stored in the database
  (`documents`). Saving never changes a file on disk, and an edit always makes a new version, so
  an email approved with one version keeps it.
- Each email may carry one resume and one cover letter (`email_attachments`). The choice is made
  while reviewing; the PDFs are rendered when the email is approved, so what goes out is exactly
  what was approved. Sending refuses an email whose approved attachment file has gone missing.
"""

from __future__ import annotations

import difflib
import html
import json
import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import date
from email.message import EmailMessage
from pathlib import Path
from typing import Mapping

import markdown as markdown_lib
from fpdf import FPDF
from fpdf.fonts import TextStyle

from .db import Database, now

logging.getLogger("fontTools").setLevel(logging.ERROR)  # font subsetting chatter, not problems

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,                       -- resume | cover_letter
    name TEXT NOT NULL,
    markdown TEXT NOT NULL,
    based_on TEXT NOT NULL DEFAULT '',        -- 'profile:NAME' or 'doc:ID' it was edited from
    job_id INTEGER,                           -- a cover letter's job; NULL for a general resume
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS email_attachments (
    email_id INTEGER NOT NULL REFERENCES emails (id),
    kind TEXT NOT NULL,                       -- resume | cover_letter
    ref TEXT NOT NULL,                        -- 'profile:NAME' or 'doc:ID'
    label TEXT NOT NULL DEFAULT '',
    filename TEXT NOT NULL DEFAULT '',        -- what the recipient sees
    file_path TEXT NOT NULL DEFAULT '',       -- the PDF rendered at approval; '' until then
    updated_at TEXT NOT NULL,
    PRIMARY KEY (email_id, kind)
);
"""

KINDS = ("resume", "cover_letter")
NONE = "none"  # a stored choice of no attachment
KIND_LABELS = {"resume": "Resume", "cover_letter": "Cover letter"}
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
PLACEHOLDER = re.compile(r"<[^<>\n]{3,}>")  # the cover letter template's <write this> markers  # an attachment bigger than this is refused, not sent


# Added after the first version: what a cover letter rests on and whether it was approved.
ADDED_COLUMNS = [
    ("documents", "status", "TEXT NOT NULL DEFAULT ''"),          # '' | draft | approved (cover letters)
    ("documents", "warnings", "TEXT NOT NULL DEFAULT '[]'"),      # JSON list, as on email drafts
    ("documents", "sources", "TEXT NOT NULL DEFAULT '[]'"),       # JSON list of {id, url, label}
    ("documents", "evidence", "TEXT NOT NULL DEFAULT '[]'"),      # JSON list of resume quotes used
    ("documents", "approved_at", "TEXT"),
]


def ensure(db: Database) -> None:
    db.conn.executescript(SCHEMA)
    for table, column, definition in ADDED_COLUMNS:
        existing = {row["name"] for row in db.conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            db.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    db.conn.commit()


# ---- resumes from config.yaml ------------------------------------------------------------------


@dataclass
class ResumeSource:
    name: str
    path: Path
    title: str = ""

    @property
    def pdf(self) -> Path | None:
        """A PDF the person made themselves, next to the Markdown, used as-is when present."""
        candidate = self.path.with_suffix(".pdf")
        return candidate if candidate.is_file() else None

    def read(self) -> str:
        return self.path.read_text(encoding="utf-8") if self.path.is_file() else ""


def resume_sources(raw: Mapping | None) -> list[ResumeSource]:
    """The resumes config.yaml lists, read tolerantly (its shape may change)."""
    raw = raw if isinstance(raw, Mapping) else {}
    out = []
    for item in raw.get("resumes") or []:
        if isinstance(item, Mapping) and item.get("name") and item.get("path"):
            out.append(ResumeSource(str(item["name"]), Path(str(item["path"])), str(item.get("title") or "")))
    if not out:
        out.append(ResumeSource("default", Path(str(raw.get("resume_path") or "data/master_resume.md"))))
    return out


def resume_named(raw: Mapping | None, name: str) -> ResumeSource | None:
    return next((r for r in resume_sources(raw) if r.name == name), None)


# ---- stored documents ---------------------------------------------------------------------------


def create(db: Database, kind: str, name: str, text: str, based_on: str = "", job_id: int | None = None,
           status: str = "", warnings: list[str] | None = None, sources: list[dict] | None = None,
           evidence: list[str] | None = None) -> int:
    """Store a new document. A cover letter starts as a draft that must be approved before use."""
    if kind not in KINDS:
        raise ValueError(f"unknown document kind {kind!r}")
    text = text.replace("\r\n", "\n").strip()
    if not text:
        raise ValueError("The document is empty.")
    ensure(db)
    name = " ".join(name.split()) or KIND_LABELS[kind]
    if kind == "cover_letter" and not status:
        status = "draft"
    cur = db.conn.execute(
        "INSERT INTO documents (kind, name, markdown, based_on, job_id, created_at, status, warnings, sources, "
        "evidence) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (kind, name, text, based_on, job_id, now(), status, json.dumps(warnings or []), json.dumps(sources or []),
         json.dumps(evidence or [])),
    )
    db.conn.commit()
    return cur.lastrowid


def get(db: Database, doc_id: int) -> sqlite3.Row | None:
    ensure(db)
    return db.conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()


class NeedsCheck(Exception):
    """A cover letter has warnings and was approved without saying they were checked."""

    def __init__(self, warnings: list[str]):
        super().__init__("document has warnings")
        self.warnings = warnings


def json_list(value: str | None) -> list:
    try:
        data = json.loads(value or "[]")
    except ValueError:
        return []
    return data if isinstance(data, list) else []


def approve(db: Database, doc_id: int, checked: bool = False) -> None:
    """Approve a cover letter for use, as emails are approved: past warnings only with `checked`."""
    row = get(db, doc_id)
    if row is None:
        raise ValueError(f"no document {doc_id}")
    warnings = json_list(row["warnings"])
    if warnings and not checked:
        raise NeedsCheck(warnings)
    db.conn.execute("UPDATE documents SET status = 'approved', approved_at = ? WHERE id = ?", (now(), doc_id))
    db.conn.commit()


def latest_cover_letter(db: Database, job_id: int, approved_only: bool = True) -> sqlite3.Row | None:
    """The newest cover letter for a job (approved, by default): what an application packet uses."""
    ensure(db)
    sql = "SELECT * FROM documents WHERE kind = 'cover_letter' AND job_id = ?"
    if approved_only:
        sql += " AND status = 'approved'"
    return db.conn.execute(sql + " ORDER BY created_at DESC, id DESC LIMIT 1", (job_id,)).fetchone()


def packet_for_job(db: Database, raw: Mapping | None, job_id: int) -> dict[str, tuple[bytes, str]]:
    """PDFs for applying to a job (apply-autofill): the resume the job was scored against and the
    newest approved cover letter, as {"resume": (bytes, name), "cover_letter": (bytes, name)}."""
    out: dict[str, tuple[bytes, str]] = {}
    row = db.conn.execute("SELECT resume FROM job_analysis WHERE job_id = ?", (job_id,)).fetchone()
    sources = resume_sources(raw)
    source = resume_named(raw, row["resume"]) if row and row["resume"] else None
    source = source or (sources[0] if sources else None)
    if source is not None and (source.pdf or source.read()):
        out["resume"] = pdf_for(db, raw, f"profile:{source.name}")
    letter = latest_cover_letter(db, job_id)
    if letter is not None:
        out["cover_letter"] = pdf_for(db, raw, f"doc:{letter['id']}")
    return out


def listing(db: Database, kind: str | None = None) -> list[sqlite3.Row]:
    ensure(db)
    sql = ("SELECT d.*, j.company, j.title AS job_title, "
           "(SELECT COUNT(*) FROM email_attachments a WHERE a.ref = 'doc:' || d.id) AS used "
           "FROM documents d LEFT JOIN jobs j ON j.id = d.job_id")
    args: tuple = ()
    if kind:
        sql += " WHERE d.kind = ?"
        args = (kind,)
    return db.conn.execute(sql + " ORDER BY d.created_at DESC, d.id DESC", args).fetchall()


def version_name(db: Database, base: str) -> str:
    """'ai_engineer v2', 'v3'... the next free name for an edit of `base`."""
    ensure(db)
    stem = re.sub(r"\s+v\d+$", "", base).strip() or "Document"
    taken = {row["name"] for row in db.conn.execute("SELECT name FROM documents")}
    n = 2
    while f"{stem} v{n}" in taken:
        n += 1
    return f"{stem} v{n}"


def source_text(db: Database, raw: Mapping | None, ref: str) -> tuple[str, str]:
    """(name, markdown) for 'profile:NAME' or 'doc:ID'; raises ValueError if it is not there."""
    kind, _, key = ref.partition(":")
    if kind == "profile":
        source = resume_named(raw, key)
        if source is None:
            raise ValueError(f"There is no resume called {key!r} in config.yaml.")
        text = source.read()
        if not text:
            raise ValueError(f"The resume file {source.path} is missing or empty.")
        return source.name, text
    if kind == "doc" and key.isdigit():
        row = get(db, int(key))
        if row is None:
            raise ValueError(f"Document {key} no longer exists.")
        return row["name"], row["markdown"]
    raise ValueError(f"Not a document reference: {ref!r}")


def label_for(db: Database, raw: Mapping | None, ref: str) -> str:
    try:
        name, _ = source_text(db, raw, ref)
    except ValueError:
        return ref
    return f"{name} (from config.yaml)" if ref.startswith("profile:") else name


# ---- rendering ----------------------------------------------------------------------------------

# Fonts with full Unicode (dashes, accents, curly quotes). The first family found is used; without
# one, the built-in Helvetica is used and characters it cannot show are replaced.
FONT_FAMILIES = [
    {"": "C:/Windows/Fonts/segoeui.ttf", "B": "C:/Windows/Fonts/segoeuib.ttf",
     "I": "C:/Windows/Fonts/segoeuii.ttf", "BI": "C:/Windows/Fonts/segoeuiz.ttf"},
    {"": "C:/Windows/Fonts/arial.ttf", "B": "C:/Windows/Fonts/arialbd.ttf",
     "I": "C:/Windows/Fonts/ariali.ttf", "BI": "C:/Windows/Fonts/arialbi.ttf"},
    {"": "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "B": "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
     "I": "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf",
     "BI": "/usr/share/fonts/truetype/dejavu/DejaVuSans-BoldOblique.ttf"},
    {"": "/System/Library/Fonts/Supplemental/Arial.ttf", "B": "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
     "I": "/System/Library/Fonts/Supplemental/Arial Italic.ttf",
     "BI": "/System/Library/Fonts/Supplemental/Arial Bold Italic.ttf"},
]
PLAIN = str.maketrans({"\u2013": "-", "\u2014": "-", "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
                       "\u2022": "-", "\u2026": "...", "\u00a0": " "})


def to_html(text: str) -> str:
    """Markdown to HTML for the preview and the PDF. Raw HTML in the text is shown as text."""
    return markdown_lib.markdown(html.escape(text, quote=False), extensions=["sane_lists"])


def render_pdf(text: str, title: str = "") -> bytes:
    """A clean one-column PDF of a Markdown document."""
    return bytes(_build_pdf(text, title).output())


def _build_pdf(text: str, title: str = "") -> FPDF:
    pdf = FPDF(format="Letter")
    pdf.set_margins(18, 16, 18)
    pdf.set_auto_page_break(True, margin=16)
    family = "helvetica"
    for fonts in FONT_FAMILIES:
        if all(Path(p).is_file() for p in fonts.values()):
            for style, path in fonts.items():
                pdf.add_font("body", style, path)
            family = "body"
            break
    if family == "helvetica":
        text = text.translate(PLAIN).encode("latin-1", "replace").decode("latin-1")
    if title:
        pdf.set_title(title)
    pdf.set_creator("job-hunter")
    pdf.add_page()
    pdf.set_font(family, size=10.5)
    ink, accent = "#1d1d1f", "#1b4f9c"
    styles = {
        "h1": TextStyle(font_family=family, font_style="B", font_size_pt=19, color=ink, t_margin=0, b_margin=0),
        "h2": TextStyle(font_family=family, font_style="B", font_size_pt=12.5, color=accent, t_margin=5, b_margin=1.5),
        "h3": TextStyle(font_family=family, font_style="B", font_size_pt=11, color=ink, t_margin=3, b_margin=1),
        "h4": TextStyle(font_family=family, font_style="B", font_size_pt=10.5, color=ink, t_margin=2, b_margin=1),
    }
    body = re.sub(r"<(p|li)>", r'<\1 line-height="1.35">', to_html(text))  # easier to read than fpdf2's default
    pdf.write_html(body, font_family=family, li_prefix_color=(90, 90, 90), tag_styles=styles,
                   warn_on_tags_not_matching=False)
    return pdf


def page_count(text: str) -> int:
    """How many pages `text` takes as a PDF."""
    return _build_pdf(text).pages_count


def pdf_for(db: Database, raw: Mapping | None, ref: str) -> tuple[bytes, str]:
    """(PDF bytes, document name) for a reference; a resume's own PDF is used when it has one."""
    kind, _, key = ref.partition(":")
    if kind == "profile":
        source = resume_named(raw, key)
        if source is not None and source.pdf is not None:
            return source.pdf.read_bytes(), source.name
    name, text = source_text(db, raw, ref)
    return render_pdf(text, title=name), name


# ---- attachments on emails ---------------------------------------------------------------------


def choices(db: Database, email_id: int) -> dict[str, sqlite3.Row]:
    ensure(db)
    rows = db.conn.execute("SELECT * FROM email_attachments WHERE email_id = ?", (email_id,)).fetchall()
    return {row["kind"]: row for row in rows}


def choose(db: Database, raw: Mapping | None, email_id: int, kind: str, ref: str) -> None:
    """Pick (or with ref '' drop) the resume or cover letter for a draft. Rendering waits for approval."""
    if kind not in KINDS:
        raise ValueError(f"unknown attachment kind {kind!r}")
    ensure(db)
    if not ref and kind == "cover_letter":
        db.conn.execute("DELETE FROM email_attachments WHERE email_id = ? AND kind = ?", (email_id, kind))
        db.conn.commit()
        return
    if not ref:
        ref = NONE  # an explicit "no resume", so the suggestion is not offered again
    else:
        source_text(db, raw, ref)  # raises if it is not there
    db.conn.execute(
        "INSERT INTO email_attachments (email_id, kind, ref, label, updated_at) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT (email_id, kind) DO UPDATE SET ref = excluded.ref, label = excluded.label, filename = '', "
        "file_path = '', updated_at = excluded.updated_at",
        (email_id, kind, ref, "" if ref == NONE else label_for(db, raw, ref), now()),
    )
    db.conn.commit()


def _filename(person: str, kind: str) -> str:
    safe = re.sub(r"[^\w .-]+", "", person, flags=re.UNICODE).strip() or "Attachment"
    return f"{safe} - {KIND_LABELS[kind]}.pdf"


def finalize(db: Database, raw: Mapping | None, email_id: int, sender_name: str, folder: Path) -> list[str]:
    """Render the chosen attachments to PDF files for an approved email. Returns problems, if any."""
    problems = []
    folder.mkdir(parents=True, exist_ok=True)
    for kind, row in choices(db, email_id).items():
        if row["ref"] == NONE:
            continue
        try:
            if row["ref"].startswith("doc:"):
                doc = get(db, int(row["ref"][4:]))
                if doc is not None and doc["kind"] == "cover_letter" and doc["status"] != "approved":
                    problems.append(f"{KIND_LABELS[kind]}: \"{doc['name']}\" is not approved yet; approve it on its page")
                    continue
            _, text = source_text(db, raw, row["ref"])
            if PLACEHOLDER.search(text):
                problems.append(f"{KIND_LABELS[kind]}: it still has a <placeholder> to fill in")
                continue
            data, _ = pdf_for(db, raw, row["ref"])
        except ValueError as exc:
            problems.append(f"{KIND_LABELS[kind]}: {exc}")
            continue
        except Exception as exc:  # noqa: BLE001 - a rendering failure is reported, not raised
            problems.append(f"{KIND_LABELS[kind]}: could not make the PDF ({type(exc).__name__}: {exc})")
            continue
        if len(data) > MAX_ATTACHMENT_BYTES:
            problems.append(f"{KIND_LABELS[kind]}: the PDF is over {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB")
            continue
        path = folder / f"{email_id:04d}-{kind}.pdf"
        path.write_bytes(data)
        db.conn.execute(
            "UPDATE email_attachments SET file_path = ?, filename = ?, updated_at = ? WHERE email_id = ? AND kind = ?",
            (str(path), _filename(sender_name, kind), now(), email_id, kind),
        )
    db.conn.commit()
    return problems


def unprepared(db: Database, email_id: int) -> str:
    """Why an email's attachments are not ready to send, or "" if they are (or it has none)."""
    for kind, row in choices(db, email_id).items():
        if row["ref"] == NONE:
            continue
        if not row["file_path"]:
            return f"its {KIND_LABELS[kind].lower()} was chosen but not prepared; approve it again in the dashboard"
        path = Path(row["file_path"])
        if not path.is_file():
            return f"its {KIND_LABELS[kind].lower()} file {path.name} is missing"
    return ""


def attach(db: Database, message: EmailMessage, email_id: int) -> list[str]:
    """Add the email's prepared attachments to `message`. Returns the file names attached."""
    names = []
    for kind in KINDS:
        row = choices(db, email_id).get(kind)
        if row is None or not row["file_path"]:
            continue
        data = Path(row["file_path"]).read_bytes()
        message.add_attachment(data, maintype="application", subtype="pdf", filename=row["filename"])
        names.append(row["filename"])
    return names


# ---- cover letter template ------------------------------------------------------------------------


def cover_letter_template(sender: Mapping, contact_name: str, company: str, job_title: str,
                          today: date | None = None) -> str:
    """A plain starting point for a cover letter. The person writes the substance."""
    name = str(sender.get("name") or "Your Name")
    contact_bits = [str(sender.get(k)) for k in ("email", "phone", "linkedin_url") if sender.get(k)]
    first = contact_name.split()[0] if contact_name else "Hiring Team"
    when = (today or date.today()).strftime("%d %B %Y").lstrip("0")
    return "\n".join([
        f"# {name}",
        " · ".join(contact_bits),
        "",
        when,
        "",
        f"Dear {first},",
        "",
        f"I am writing about the {job_title} role at {company}. "
        "<One or two sentences on why this role, at this company.>",
        "",
        "<What you have done that matches what the role needs: two or three concrete examples, "
        "with numbers from your resume.>",
        "",
        "<What you would do in the first months, or why the team's work interests you.>",
        "",
        "Thank you for your time. I would be glad to talk.",
        "",
        "Sincerely,",
        "",
        name,
    ])


# ---- what changed between two versions ----------------------------------------------------------


@dataclass
class DiffLine:
    kind: str  # same | added | removed | changed
    html: str  # escaped text, with <ins>/<del> around changed words for a changed line


def _words(line: str) -> list[str]:
    return re.findall(r"\s+|[^\s]+", line)


def _word_diff(old: str, new: str) -> str:
    a, b = _words(old), _words(new)
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            out.append(html.escape("".join(a[i1:i2])))
            continue
        if i2 > i1:
            out.append(f"<del>{html.escape(''.join(a[i1:i2]))}</del>")
        if j2 > j1:
            out.append(f"<ins>{html.escape(''.join(b[j1:j2]))}</ins>")
    return "".join(out)


def diff(old: str, new: str) -> tuple[list[DiffLine], dict[str, int]]:
    """Line-by-line changes from `old` to `new`, with changed words marked inside changed lines.

    Returns the lines and a count of lines added, removed and changed.
    """
    # Trailing blank lines and spaces are not changes anyone means.
    a = [line.rstrip() for line in old.replace("\r\n", "\n").rstrip().split("\n")]
    b = [line.rstrip() for line in new.replace("\r\n", "\n").rstrip().split("\n")]
    lines: list[DiffLine] = []
    counts = {"added": 0, "removed": 0, "changed": 0}
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            lines += [DiffLine("same", html.escape(line)) for line in a[i1:i2]]
        elif op == "delete":
            lines += [DiffLine("removed", html.escape(line)) for line in a[i1:i2]]
            counts["removed"] += i2 - i1
        elif op == "insert":
            lines += [DiffLine("added", html.escape(line)) for line in b[j1:j2]]
            counts["added"] += j2 - j1
        else:  # replace: pair lines up; similar pairs show word changes, the rest whole lines
            old_block, new_block = a[i1:i2], b[j1:j2]
            for k in range(max(len(old_block), len(new_block))):
                before = old_block[k] if k < len(old_block) else None
                after = new_block[k] if k < len(new_block) else None
                if before is not None and after is not None and \
                        difflib.SequenceMatcher(None, before, after).ratio() >= 0.4:
                    lines.append(DiffLine("changed", _word_diff(before, after)))
                    counts["changed"] += 1
                    continue
                if before is not None:
                    lines.append(DiffLine("removed", html.escape(before)))
                    counts["removed"] += 1
                if after is not None:
                    lines.append(DiffLine("added", html.escape(after)))
                    counts["added"] += 1
    return lines, counts


def base_of(db: Database, raw: Mapping | None, doc_id: int) -> str:
    """The reference a document should be compared with: what it was made from, else the suggested
    base for its kind (the default resume for a resume)."""
    row = get(db, doc_id)
    if row is None:
        return ""
    if row["based_on"]:
        return row["based_on"]
    if row["kind"] == "resume":
        sources = resume_sources(raw)
        return f"profile:{sources[0].name}" if sources else ""
    return ""
