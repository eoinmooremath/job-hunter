"""Ashby application forms (jobs.ashbyhq.com).

The public board API (api.ashbyhq.com/posting-api/job-board/<slug>) lists postings but not their
forms. The job page itself loads the form from a public GraphQL endpoint,
jobs.ashbyhq.com/api/non-user-graphql, with the `jobPosting` query used below. It needs no key and
returns:

- applicationForm.sections[].fieldEntries[]: each with isRequired, descriptionHtml, isHidden and a
  `field` object holding path, title, type and, for selects, selectableValues [{label, value}].
  Standard fields have paths starting "_systemfield_" (name, email, resume, location). Forms
  imported from Greenhouse keep its names ("phone", "cover_letter", "question_123").
- surveyForms[]: the voluntary EEO survey (gender, race, veteran status, disability), the same
  shape. Every survey field is voluntary and is never answered for the user.

Field types seen live: String, Email, Phone, LongText, Boolean, ValueSelect, MultiValueSelect,
Location, Date, File. The form is only read here, with a read-only query; nothing submits it.
"""

from __future__ import annotations

import httpx

from ..http import ApiError, request
from .forms import ApplicationForm, FormError, FormField, Option, plain

GRAPHQL_URL = "https://jobs.ashbyhq.com/api/non-user-graphql"

FIELD_ENTRY = "... on FormFieldEntry { id field isRequired descriptionHtml isHidden }"
QUERY = (
    "query ApiJobPosting($organizationHostedJobsPageName: String!, $jobPostingId: String!) { "
    "jobPosting(organizationHostedJobsPageName: $organizationHostedJobsPageName, jobPostingId: $jobPostingId) { "
    "id title "
    f"applicationForm {{ id sections {{ title descriptionHtml fieldEntries {{ {FIELD_ENTRY} }} }} }} "
    f"surveyForms {{ id sections {{ title descriptionHtml fieldEntries {{ {FIELD_ENTRY} }} }} }} "
    "} }"
)

KINDS = {
    "String": "text", "Email": "email", "Phone": "phone", "LongText": "long_text", "Boolean": "boolean",
    "ValueSelect": "select", "MultiValueSelect": "multi_select", "Location": "location", "Date": "date",
    "File": "file", "Number": "number", "Url": "url",
}

SYSTEM_PATHS = {
    "_systemfield_name": "name", "_systemfield_email": "email", "_systemfield_resume": "resume",
    "_systemfield_location": "location", "_systemfield_phone": "phone", "phone": "phone",
    "cover_letter": "cover_letter", "_systemfield_cover_letter": "cover_letter",
}


def posting_url(slug: str, posting_id: str) -> str:
    return f"https://jobs.ashbyhq.com/{slug}/{posting_id}"


def fetch_form(client: httpx.Client, slug: str, posting_id: str) -> ApplicationForm:
    body = {
        "operationName": "ApiJobPosting",
        "variables": {"organizationHostedJobsPageName": slug, "jobPostingId": posting_id},
        "query": QUERY,
    }
    try:
        data = request(client, "ashby", "POST", f"{GRAPHQL_URL}?op=ApiJobPosting", json=body).json()
    except (ApiError, ValueError) as exc:
        raise FormError(f"Ashby did not return the form for {slug}/{posting_id}: {exc}") from exc
    return parse_form(data, slug, posting_id)


def _fields(form: dict | None, voluntary: bool) -> list[FormField]:
    out = []
    for section in (form or {}).get("sections") or []:
        heading = plain(section.get("title"))
        for entry in section.get("fieldEntries") or []:
            field = entry.get("field") or {}
            if entry.get("isHidden") or field.get("isDeactivated") or not field.get("path"):
                continue
            path, raw_type = field["path"], field.get("type") or ""
            kind = KINDS.get(raw_type, "unknown")
            if kind == "select" and field.get("isMany"):
                kind = "multi_select"
            options = [Option(label=plain(v.get("label")), value=str(v.get("value")))
                       for v in field.get("selectableValues") or [] if not v.get("isArchived")]
            out.append(FormField(
                key=path,
                label=plain(field.get("title")) or plain(field.get("humanReadablePath")) or path,
                kind=kind,
                required=bool(entry.get("isRequired")),
                description=plain(entry.get("descriptionHtml")),
                section=heading,
                options=options,
                system=SYSTEM_PATHS.get(path, ""),
                voluntary=voluntary or path.startswith("_systemfield_eeoc"),
                raw_type=raw_type,
            ))
    return out


def parse_form(data: dict, slug: str, posting_id: str) -> ApplicationForm:
    if data.get("errors"):
        raise FormError(f"Ashby refused the form query: {data['errors'][0].get('message', '')}")
    posting = (data.get("data") or {}).get("jobPosting")
    if not posting:
        raise FormError(f"Ashby has no open posting {posting_id} on the {slug} board.")
    if not posting.get("applicationForm"):
        raise FormError(f"Ashby posting {slug}/{posting_id} has no application form.")
    fields = _fields(posting["applicationForm"], voluntary=False)
    notes = []
    for survey in posting.get("surveyForms") or []:
        fields += _fields(survey, voluntary=True)
    if posting.get("surveyForms"):
        notes.append("The form ends with a voluntary survey (EEO). It is left for you to answer or skip.")
    url = posting_url(slug, posting_id)
    return ApplicationForm(
        ats="ashby", company_slug=slug, posting_id=posting_id, title=posting.get("title") or "",
        posting_url=url, apply_url=f"{url}/application", source_url=GRAPHQL_URL, fields=fields, notes=notes,
    )
