"""What to attach to an application: the resume file and the cover letter for one job.

These two functions are the only places the packet asks for documents, so the document store on
branch claude/dashboard-polish (job_hunter/documents.py: resume versions, cover letters, PDFs)
can be plugged in here when the branches are merged:

- resume_file_for_job  -> documents.resume_pdf_for_job(...)
- cover_letter_for_job -> the approved cover letter for the job, from documents

Until then the resume is the file listed in data/applicant.yaml for the resume profile chosen for
the job, or that profile's own text file, and there is never a cover letter: a field asking for one
is left for the user. Nothing here writes or renders a document.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from ..config import Config, ResumeProfile
from .profile import Applicant


@dataclass
class Attachment:
    path: str = ""      # a file to upload, if there is one
    text: str = ""      # text to paste into a text box, if there is one
    note: str = ""      # where it came from, shown next to the answer
    warning: str = ""   # something the user should check before using it


def resume_file_for_job(config: Config, applicant: Applicant, job: Mapping, profile: ResumeProfile) -> Attachment:
    """The resume file to upload for `job`, which was matched to `profile` (Config.pick_resume)."""
    path = applicant.resume_file(profile.name)
    if path:
        return Attachment(path=path, note=f"the file listed for the {profile.name} resume in applicant.yaml")
    return Attachment(
        path=profile.path,
        note=f"the {profile.name} resume's text file from config.yaml",
        warning=f"No resume file to upload is listed for the {profile.name} resume (resume_files in "
                f"applicant.yaml), so this is the text version: upload a PDF of it instead.",
    )


def cover_letter_for_job(config: Config, job: Mapping) -> Attachment | None:
    """The approved cover letter for `job`, or None. None for now: cover letters are not written here."""
    return None
