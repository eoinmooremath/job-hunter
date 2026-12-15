"""Lever application forms (jobs.lever.co).

Lever's postings API (api.lever.co/v0/postings/<slug>) has no form questions, so the form is read
from the HTML of the posting's apply page, https://jobs.lever.co/<slug>/<id>/apply, with one plain
GET (no browser, no script run). On that page:

- every question is an <li class="application-question ...">, with its label in
  <div class="application-label ..."> (a "✱" marks it required) and its inputs below;
- standard inputs are named name, email, phone, location, org (current company), resume,
  comments (additional information) and urls[LinkedIn], urls[GitHub], urls[Portfolio], ...;
- custom questions come in "cards": inputs named cards[<card id>][field<n>], and a hidden input
  cards[<card id>][baseTemplate] holding the card as JSON ({text, fields: [{type, text,
  description, required, options}]}). The label's class gives the type: text, textarea,
  multiple-choice, multiple-select or dropdown;
- US postings add a voluntary EEO block (inputs named eeo[gender], eeo[race], eeo[veteran],
  eeo[disability]); it is never answered here;
- the page carries an hCaptcha for its submit button. Nothing here submits, so it is never touched.
"""

from __future__ import annotations

import html
import json
import re

import httpx

from ..http import ApiError, request
from .forms import ApplicationForm, FormError, FormField, Option, plain

_QUESTION = re.compile(r'<li class="application-question(?:\s[^"]*)?"[^>]*>', re.I)
_HEADING = re.compile(r"<h4[^>]*>(.*?)</h4>", re.I | re.S)
_LABEL = re.compile(r'<div class="application-label([^"]*)">(.*?)</div>\s*(?:</div>|<div class="application-field)', re.I | re.S)
_NAME = re.compile(r'<(input|select|textarea)\b([^>]*?)\bname="([^"]+)"', re.I)
_TEMPLATE = re.compile(r'value="([^"]*)"\s+name="cards\[([^\]]+)\]\[baseTemplate\]"', re.I)
_CHOICE = re.compile(r'<input\b[^>]*type="(?:radio|checkbox)"[^>]*?value="([^"]*)"', re.I)
_CHOICE_ALT = re.compile(r'<input\b[^>]*value="([^"]*)"[^>]*type="(?:radio|checkbox)"', re.I)
_OPTION = re.compile(r'<option\s+value="([^"]*)"[^>]*>(.*?)</option>', re.I | re.S)

CARD_KINDS = {"text": "text", "textarea": "long_text", "multiple-choice": "select", "multiple-select": "multi_select",
              "dropdown": "select"}
STANDARD = {
    "name": ("text", "name"), "email": ("email", "email"), "phone": ("phone", "phone"),
    "location": ("location", "location"), "org": ("text", "current_company"), "resume": ("file", "resume"),
    "comments": ("long_text", ""), "urls[LinkedIn]": ("url", "linkedin"), "urls[GitHub]": ("url", "github"),
    "urls[Portfolio]": ("url", "website"), "urls[Other]": ("url", "website"), "urls[Twitter]": ("url", "twitter"),
}
_SKIP = {"h-captcha-response", "selectedLocation", "resumeStorageId", "linkedInData", "accountId", "origin",
         "referer", "socialReferralKey", "socialSource", "source", "timezone"}


def apply_url(slug: str, posting_id: str) -> str:
    return f"https://jobs.lever.co/{slug}/{posting_id}/apply"


def fetch_form(client: httpx.Client, slug: str, posting_id: str) -> ApplicationForm:
    try:
        page = request(client, "lever", "GET", apply_url(slug, posting_id)).text
    except ApiError as exc:
        if exc.status == 404:
            raise FormError(f"Lever has no open posting {posting_id} on the {slug} board.") from exc
        raise FormError(f"Lever did not return the apply page for {slug}/{posting_id}: {exc}") from exc
    return parse_form(page, slug, posting_id)


def _card_descriptions(page: str) -> dict[str, str]:
    """Help text for each custom field, keyed by input name, from the cards' JSON."""
    out = {}
    for match in _TEMPLATE.finditer(page):
        try:
            card = json.loads(html.unescape(match.group(1)))
        except ValueError:
            continue
        for index, field in enumerate(card.get("fields") or []):
            out[f"cards[{match.group(2)}][field{index}]"] = plain(field.get("description"))
    return out


def parse_form(page: str, slug: str, posting_id: str) -> ApplicationForm:
    start, end = page.find("<form"), page.find("</form>")
    if start < 0:
        raise FormError(f"The Lever page for {slug}/{posting_id} has no application form (closed, or the page changed).")
    form = page[start:end if end > start else len(page)]
    descriptions = _card_descriptions(form)
    headings = [(m.start(), plain(m.group(1))) for m in _HEADING.finditer(form)]
    starts = [m.start() for m in _QUESTION.finditer(form)]
    fields: list[FormField] = []
    seen: set[str] = set()
    for i, pos in enumerate(starts):
        block = form[pos:starts[i + 1] if i + 1 < len(starts) else len(form)]
        label_match = _LABEL.search(block)
        names = [(tag.lower(), attrs, name) for tag, attrs, name in _NAME.findall(block)
                 if name not in _SKIP and not name.endswith("[baseTemplate]")]
        if not label_match or not names:
            continue
        tag, attrs, key = names[0]
        if key in seen:
            continue
        seen.add(key)
        label_class, label_html = label_match.groups()
        required = "✱" in label_html or "required" in attrs.split("name=")[0]
        label = plain(re.sub(r'<span class="required".*?</span>', "", label_html, flags=re.S))
        section = next((text for at, text in reversed(headings) if at < pos), "")
        if key in STANDARD:
            kind, system = STANDARD[key]
        elif key.startswith("eeo["):
            kind, system = "select", ""
        else:
            card_type = next((c for c in label_class.split() if c in CARD_KINDS), "")
            kind, system = CARD_KINDS.get(card_type, "text" if tag == "input" else "long_text"), ""
        options = [Option(label=plain(v), value=html.unescape(v))
                   for v in dict.fromkeys(_CHOICE.findall(block) + _CHOICE_ALT.findall(block))]
        options += [Option(label=plain(text), value=html.unescape(value))
                    for value, text in _OPTION.findall(block) if value]
        if kind == "select" and {o.label.lower() for o in options} == {"yes", "no"}:
            kind = "boolean"
        fields.append(FormField(
            key=key, label=label or key, kind=kind, required=required, description=descriptions.get(key, ""),
            section=section, options=options, system=system, voluntary=key.startswith("eeo["),
            raw_type=f"{tag}:{label_class.strip()}",
        ))
    if not fields:
        raise FormError(f"No questions found on the Lever page for {slug}/{posting_id}; the page format may have changed.")
    notes = ["Lever's form was read from its apply page's HTML, which can change without notice: compare "
             "the packet with the real form."]
    if any(f.voluntary for f in fields):
        notes.append("The form has voluntary EEO questions. They are left for you.")
    title = re.search(r"<title>(.*?)</title>", page, re.S)
    return ApplicationForm(
        ats="lever", company_slug=slug, posting_id=posting_id,
        title=plain(title.group(1)).split(" - ", 1)[-1] if title else "",
        posting_url=f"https://jobs.lever.co/{slug}/{posting_id}", apply_url=apply_url(slug, posting_id),
        source_url=apply_url(slug, posting_id), fields=fields, notes=notes,
    )
