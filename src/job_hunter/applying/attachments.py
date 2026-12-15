"""What to attach to an application: the resume file and the cover letter for one job.

These two functions are the only places a packet asks for documents. Both go through the document
store (job_hunter/documents.py), the same one outreach emails attach from:

- resume_file_for_job: in order, the file listed for the job's resume profile in
  data/applicant.yaml (your explicit choice); a PDF you made next to the resume's Markdown
  (data/resumes/ai_engineer.md -> data/resumes/ai_engineer.pdf); else the Markdown rendered to a
  PDF, as an email attachment would be. Only when none of those can be had is the text file
  offered, with a warning.
- cover_letter_for_job: the newest approved cover letter for the job, as a PDF for an upload field
  and as its body (from the salutation on) for a text box. A letter that is drafted but not
  approved is not used; the field is left for you with a note saying so.

Rendered PDFs go to data/applications/files/<job>/, named "<Your Name> - Resume.pdf" and
"<Your Name> - Cover letter.pdf", which is the name an employer sees.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from .. import documents
from ..config import Config, ResumeProfile
from ..cover_letters import letter_body
from ..db import Database
from .profile import Applicant

log = logging.getLogger(__name__)


@dataclass
class Attachment:
    path: str = ""      # a file to upload, if there is one
    text: str = ""      # text to paste into a text box, if there is one
    note: str = ""      # where it came from, shown next to the answer
    warning: str = ""   # something the user should check before using it


def files_dir(config: Config, job: Mapping) -> Path:
    """Where a job's rendered application PDFs go."""
    slug = re.sub(r"[^a-z0-9]+", "-", str(job["company"] or "").lower()).strip("-")[:30] or "job"
    return Path(config.database).parent / "applications" / "files" / f"{int(job['id']):04d}-{slug}"


def _pdf_name(applicant: Applicant, kind: str) -> str:
    safe = re.sub(r"[^\w .-]+", "", applicant.full_name(), flags=re.UNICODE).strip() or "Applicant"
    return f"{safe} - {documents.KIND_LABELS[kind]}.pdf"


def _write(folder: Path, name: str, data: bytes) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(data)
    return str(path)


def resume_file_for_job(config: Config, applicant: Applicant, job: Mapping, profile: ResumeProfile,
                        folder: Path | None = None) -> Attachment:
    """The resume file to upload for `job`, which was matched to `profile` (Config.pick_resume)."""
    listed = applicant.resume_file(profile.name)
    if listed:
        return Attachment(path=listed, note=f"the file listed for the {profile.name} resume in applicant.yaml")
    own_pdf = Path(profile.path).with_suffix(".pdf")
    if own_pdf.is_file():
        return Attachment(path=str(own_pdf), note=f"your PDF of the {profile.name} resume, next to its text file")
    text = profile.read()
    if text:
        try:
            data = documents.render_pdf(text, title=f"{applicant.full_name()} - Resume".strip(" -"))
            path = _write(folder or files_dir(config, job), _pdf_name(applicant, "resume"), data)
            return Attachment(path=path, note=f"the {profile.name} resume, made into a PDF from its text file",
                              warning=f"This PDF was made from the {profile.name} resume's text. Open it before "
                                      "you upload it; a PDF of your own next to the text file is used instead "
                                      "when there is one.")
        except Exception as exc:  # a font or layout problem should not stop the packet
            log.warning("could not render the %s resume to PDF: %s", profile.name, exc)
    return Attachment(
        path=profile.path,
        note=f"the {profile.name} resume's text file from config.yaml",
        warning=f"No PDF of the {profile.name} resume could be found or made, so this is the text version: "
                "upload a PDF of it instead.",
    )


def cover_letter_for_job(config: Config, job: Mapping, db: Database | None = None,
                         applicant: Applicant | None = None, folder: Path | None = None) -> Attachment | None:
    """The newest approved cover letter for `job`, or None when there is no letter at all."""
    if db is None:
        return None
    letter = documents.latest_cover_letter(db, int(job["id"]))
    if letter is None:
        draft = documents.latest_cover_letter(db, int(job["id"]), approved_only=False)
        if draft is None:
            return None
        return Attachment(note=f"cover letter {draft['id']} ({draft['name']})",
                          warning=f"A cover letter is drafted for this job ({draft['name']}) but not approved. "
                                  "Approve it under Resumes & letters, then rebuild this packet to use it.")
    attachment = Attachment(text=letter_body(letter["markdown"]).strip(),
                            note=f"your approved cover letter {letter['name']}")
    try:
        data = documents.render_pdf(letter["markdown"], title=letter["name"])
        name = _pdf_name(applicant, "cover_letter") if applicant else f"Cover letter {letter['id']}.pdf"
        attachment.path = _write(folder or files_dir(config, job), name, data)
    except Exception as exc:
        log.warning("could not render cover letter %s to PDF: %s", letter["id"], exc)
        attachment.warning = "The cover letter could not be made into a PDF; paste its text or attach it yourself."
    return attachment
