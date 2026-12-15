"""Greenhouse application forms.

The public board API gives the whole form for one posting with `?questions=true`:

  GET https://boards-api.greenhouse.io/v1/boards/<slug>/jobs/<id>?questions=true

- questions[]: {label, required, description (HTML), fields: [{name, type, values: [{label, value}]}]}.
  One question can have several inputs: "Resume/CV" is an upload (input_file) or pasted text
  (textarea). Standard inputs are named first_name, last_name, email, phone, resume, cover_letter;
  custom ones question_<id>. Types: input_text, textarea, input_file, input_hidden,
  multi_value_single_select, multi_value_multi_select.
- location_questions[]: a location box plus hidden latitude and longitude.
- compliance[]: US EEO questions (type "eeoc"): veteran status, disability, gender, race.
- demographic_questions: {header, description, questions: [{id, label, required, type,
  answer_options: [{id, label, decline_to_answer}]}]}: the newer voluntary survey. Some boards mark
  these required; they still always offer "I don't wish to answer", and are never answered here.
- data_compliance[]: GDPR consent settings.

The form is only read; nothing posts an application to Greenhouse.
"""

from __future__ import annotations

import httpx

from ..http import ApiError, request
from .forms import ApplicationForm, FormError, FormField, Option, plain

KINDS = {
    "input_text": "text", "textarea": "long_text", "input_file": "file",
    "multi_value_single_select": "select", "multi_value_multi_select": "multi_select",
}
SYSTEM_NAMES = {
    "first_name": "first_name", "last_name": "last_name", "email": "email", "phone": "phone",
    "resume": "resume", "cover_letter": "cover_letter", "location": "location",
    "preferred_name": "preferred_name",
}


def api_url(slug: str, posting_id: str) -> str:
    return f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{posting_id}"


def fetch_form(client: httpx.Client, slug: str, posting_id: str) -> ApplicationForm:
    try:
        data = request(client, "greenhouse", "GET", api_url(slug, posting_id), params={"questions": "true"}).json()
    except ApiError as exc:
        if exc.status == 404:
            raise FormError(f"Greenhouse has no open posting {posting_id} on the {slug} board.") from exc
        raise FormError(f"Greenhouse did not return the form for {slug}/{posting_id}: {exc}") from exc
    except ValueError as exc:
        raise FormError(f"Greenhouse returned something that is not JSON for {slug}/{posting_id}.") from exc
    return parse_form(data, slug, posting_id)


def _question(question: dict, section: str, voluntary: bool = False) -> FormField | None:
    inputs = [f for f in question.get("fields") or [] if f.get("type") != "input_hidden"]
    if not inputs:
        return None
    first = inputs[0]
    kind = KINDS.get(first.get("type") or "", "unknown")
    options = [Option(label=plain(v.get("label")), value=str(v.get("value"))) for v in first.get("values") or []]
    if kind == "select" and {o.label.lower() for o in options} == {"yes", "no"}:
        kind = "boolean"
    return FormField(
        key=first.get("name") or "",
        label=plain(question.get("label")),
        kind=kind,
        required=bool(question.get("required")),
        description=plain(question.get("description")),
        section=section,
        options=options,
        system=SYSTEM_NAMES.get(first.get("name") or "", ""),
        voluntary=voluntary,
        raw_type=first.get("type") or "",
        alt_keys=[f.get("name") or "" for f in inputs[1:]],
    )


def parse_form(data: dict, slug: str, posting_id: str) -> ApplicationForm:
    if not data.get("questions"):
        raise FormError(f"Greenhouse posting {slug}/{posting_id} came without its questions.")
    fields = [f for q in data["questions"] if (f := _question(q, "Application"))]
    fields += [f for q in data.get("location_questions") or [] if (f := _question(q, "Location"))]
    notes = []
    for block in data.get("compliance") or []:
        for q in block.get("questions") or []:
            field = _question(q, f"Voluntary self-identification ({block.get('type', '')})", voluntary=True)
            if field:
                fields.append(field)
    demographic = data.get("demographic_questions") or {}
    for q in demographic.get("questions") or []:
        fields.append(FormField(
            key=f"demographic_{q.get('id')}",
            label=plain(q.get("label")),
            kind="multi_select" if q.get("type") == "multi_value_multi_select" else "select",
            required=bool(q.get("required")),
            section=plain(demographic.get("header")) or "Voluntary self-identification",
            options=[Option(label=plain(o.get("label")), value=str(o.get("id"))) for o in q.get("answer_options") or []],
            voluntary=True,
            raw_type=q.get("type") or "",
        ))
    if data.get("compliance") or demographic.get("questions"):
        notes.append("The form has voluntary self-identification questions (EEO). They are left for you.")
    for block in data.get("data_compliance") or []:
        if block.get("requires_consent") or block.get("requires_processing_consent") or block.get("requires_retention_consent"):
            notes.append(f"The form asks for your consent to data processing ({block.get('type', '')}). Give it yourself.")
    link = data.get("absolute_url") or f"https://job-boards.greenhouse.io/{slug}/jobs/{posting_id}"
    return ApplicationForm(
        ats="greenhouse", company_slug=slug, posting_id=str(posting_id), title=data.get("title") or "",
        posting_url=link, apply_url=link, source_url=api_url(slug, posting_id), fields=fields, notes=notes,
    )
