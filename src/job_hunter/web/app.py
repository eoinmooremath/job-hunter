"""FastAPI app for the local dashboard. Server-rendered with Jinja2; single user, no auth.

`job-hunter serve` binds it to 127.0.0.1 only. Every page opens its own database connection,
so the CLI can run alongside it.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
import csv
import hashlib
import json
import imaplib
import io
from typing import Callable, ContextManager, Iterator, Mapping
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from .. import documents, drafting, gmail
from ..config import LAYOUTS, OutreachSettings, SenderSettings
from ..applying import packets
from ..applying.fill import SOURCE_LABELS
from ..db import OUTCOMES, Database
from ..sending import (
    MailerFactory, MailServer, SendingSettings, check_replies, imap_login, load_raw_config, local_now, next_send_slot, send_due,
    smtp_mailer, to_utc_iso,
)
from . import charts
from .readers import draft_text, file_fingerprint, read_analysis, read_json_list, save_draft

HERE = Path(__file__).parent
ROLES = ("hiring_manager", "recruiter", "other")
ROLE_LABELS = {"hiring_manager": "Hiring manager", "recruiter": "Recruiter", "other": "Other"}
VARIANTS = ("disclosure_late", "disclosure_early")
OUTCOME_LABELS = {"replied": "Replied", "callback": "Callback", "interview": "Interview",
                  "not_interested": "Not interested", "bounced": "Bounced"}


# ---- formatting helpers for the templates ---------------------------------------------


def local_time(value: str | None, with_year: bool = False) -> str:
    """A stored UTC ISO time shown in this machine's local time."""
    if not value:
        return ""
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return value
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone().strftime("%a %d %b %Y, %H:%M" if with_year else "%a %d %b, %H:%M")


def asset_version() -> str:
    """A short hash of the static files, added to their URLs so a browser never keeps stale CSS or JS."""
    digest = hashlib.sha256()
    for name in ("style.css", "app.js"):
        path = HERE / "static" / name
        if path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


def csv_safe(value) -> str:
    """A cell a spreadsheet will not run as a formula (names and titles come from the web)."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def as_local(value: str | None) -> datetime | None:
    """A stored UTC ISO time as a local, aware datetime (None if missing or unreadable)."""
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone()


def picker_value(moment: datetime) -> str:
    """The value a <input type="datetime-local"> expects."""
    return moment.strftime("%Y-%m-%dT%H:%M")


def parse_picker(value: str) -> datetime:
    """A datetime-local value (local time, no zone) as an aware local datetime."""
    try:
        return datetime.fromisoformat(value.strip()).astimezone()
    except ValueError:
        raise ValueError(f"{value!r} is not a date and time.") from None


def safe_url(value: str | None) -> str:
    """Links come from scraped postings: only http(s) ones are made clickable."""
    value = (value or "").strip()
    return value if value.lower().startswith(("http://", "https://")) else ""


def posting_link(url: str | None, label: str = "Job posting") -> Markup:
    """A link out to the real posting, opened in a new tab; nothing for a missing or odd URL."""
    href = safe_url(url)
    if not href:
        return Markup("")
    return Markup('<a class="posting-link" href="{}" target="_blank" rel="noopener noreferrer">{} &#8599;</a>').format(
        href, label)


def who_badge(role: str | None, relation: str | None = "") -> Markup:
    """The contact's badge: what they are to the opening when that was checked (people.py), else
    the ranking's role."""
    from ..people import RELATION_LABELS

    label = RELATION_LABELS.get(relation or "") or ROLE_LABELS.get(role or "", role or "")
    css = f"rel-{relation}" if relation in RELATION_LABELS else f"role-{role}"
    return Markup('<span class="badge {}">{}</span>').format(css, label)


def fit_class(score) -> str:
    if score is None:
        return "muted"
    return "good" if score >= 75 else "ok" if score >= 60 else "low"


def rate(part: int, whole: int) -> str:
    if not whole:
        return "–"
    return f"{part} of {whole} ({round(100 * part / whole)}%)"


def redirect(path: str, msg: str = "", err: str = "", anchor: str = "") -> RedirectResponse:
    query = urlencode({k: v for k, v in (("msg", msg), ("err", err)) if v})
    return RedirectResponse(path + (f"?{query}" if query else "") + (f"#{anchor}" if anchor else ""),
                            status_code=303)


# ---- the app ------------------------------------------------------------------------------


def create_app(db_path: str | Path, config_path: str | Path = "config.yaml", raw_config: Mapping | None = None,
               mailer_factory: MailerFactory | None = None, env: Mapping[str, str] | None = None,
               clock: Callable[[], datetime] | None = None, banner: str = "",
               imap_factory: Callable[[], ContextManager[imaplib.IMAP4]] | None = None,
               gmail_links: bool | None = None, writer_factory: Callable[[], tuple] | None = None,
               fill_launcher: Callable[[int], None] | None = None,
               build_launcher: Callable[[int], Path] | None = None) -> FastAPI:
    """Build the dashboard.

    `raw_config` (tests) replaces reading `config_path`; otherwise config.yaml is read again on
    every page, so a change to the sending settings takes effect without a restart.
    `banner` is shown in the side bar on every page (the demo uses it).
    `mailer_factory` (tests) replaces the SMTP connection built from `env` (default: os.environ).
    `imap_factory` (tests, demo) replaces the IMAP connection to Gmail built from `env`.
    `gmail_links` forces the Gmail buttons on or off; by default they show when the account is Gmail.
    `writer_factory` (tests) returns (backend, model) for model-written cover letters, in place of
    the `llm` settings in config.yaml.
    `fill_launcher` (tests) replaces opening the browser window that fills a packet's real form.
    `build_launcher` (tests) replaces building a job's application packet in the background.
    """

    def launch_fill(app_id: int) -> None:
        """A separate process, so the dashboard keeps working while the browser window is open."""
        import subprocess
        import sys

        subprocess.Popen([sys.executable, "-m", "job_hunter.applying.browser", str(app_id), "--db", str(db_path),
                          "--config", str(config_path)])

    def launch_build(job_id: int) -> Path:
        """Build a job's packet in a separate process (it fetches the form and may ask the model)."""
        import subprocess
        import sys

        log = Path(db_path).parent / "applications" / f"build-job-{job_id}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        code = "import sys; from job_hunter.cli import main; raise SystemExit(main(sys.argv[1:]))"
        with log.open("w", encoding="utf-8") as out:
            subprocess.Popen([sys.executable, "-c", code, "--config", str(config_path), "apply", str(job_id)],
                             stdout=out, stderr=subprocess.STDOUT)
        return log

    fill = fill_launcher or launch_fill
    build = build_launcher or launch_build
    app = FastAPI(title="job-hunter", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["local"] = local_time
    templates.env.filters["safe_url"] = safe_url
    templates.env.globals.update(fit_class=fit_class, rate=rate, ROLE_LABELS=ROLE_LABELS, posting_link=posting_link, who_badge=who_badge,
                                 OUTCOME_LABELS=OUTCOME_LABELS, OUTCOMES=OUTCOMES, ROLES=ROLES, VARIANTS=VARIANTS,
                                 banner=banner, asset_version=asset_version())
    now = clock or local_now
    attachments_dir = Path(db_path).parent / "attachments"

    def get_db() -> Iterator[Database]:
        db = Database(db_path)
        try:
            yield db
        finally:
            db.close()

    def raw() -> Mapping:
        return raw_config if raw_config is not None else load_raw_config(config_path)

    def settings() -> SendingSettings:
        return SendingSettings.from_raw(raw())

    def mail_server() -> MailServer:
        return MailServer.from_env(env if env is not None else os.environ)

    def mailer() -> MailerFactory | None:
        if mailer_factory is not None:
            return mailer_factory
        server = mail_server()
        return None if server.missing() else (lambda: smtp_mailer(server))

    def imap() -> Callable[[], ContextManager[imaplib.IMAP4]]:
        if imap_factory is not None:
            return imap_factory
        server = mail_server()
        return lambda: imap_login(server)

    def gmail_account() -> str:
        return settings().from_email or mail_server().user

    def use_gmail() -> bool:
        return gmail_links if gmail_links is not None else gmail.is_gmail(mail_server(), settings().from_email)

    def follow_up_days() -> int:
        value = (raw().get("outreach") or {}).get("follow_up_days", 7) if isinstance(raw().get("outreach"), Mapping) else 7
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 7

    def followups(db: Database) -> list:
        return db.followups_due(to_utc_iso(now() - timedelta(days=follow_up_days())))

    def letter_checks(db: Database, markdown: str, job_id: int | None, base_doc) -> dict:
        """Warnings, sources and evidence for a cover letter saved from the editor."""
        from .. import cover_letters

        resume, posting = "", ""
        if job_id is not None:
            try:
                material = cover_letters.gather(db, raw(), job_id)
                resume, posting = material.resume, material.posting
            except ValueError:
                pass
        if not resume:
            sources = documents.resume_sources(raw())
            resume = sources[0].read() if sources else ""
        warnings = cover_letters.check_text(markdown, resume, posting)
        if base_doc is not None and (base_doc["based_on"] == "model" or documents.json_list(base_doc["evidence"])):
            warnings.append("Edited by hand: new claims are not traced to resume lines. Read it against your resume.")
        return {"warnings": warnings,
                "sources": documents.json_list(base_doc["sources"]) if base_doc is not None else [],
                "evidence": documents.json_list(base_doc["evidence"]) if base_doc is not None else []}

    def resume_options(db: Database) -> list[tuple[str, str]]:
        """(ref, label) for every resume: those in config.yaml first, then versions made here."""
        options = [(f"profile:{r.name}", f"{r.name} (config.yaml{', own PDF' if r.pdf else ''})")
                   for r in documents.resume_sources(raw())]
        options += [(f"doc:{d['id']}", d["name"] + (f" · {d['company']}" if d["company"] else ""))
                    for d in documents.listing(db, "resume")]
        return options

    def attachment_view(db: Database, row) -> dict:
        """What a draft card shows: the suggested resume, and the current choices (the suggestion
        until the person picks something else)."""
        chosen = documents.choices(db, row["id"])
        profiles = {r.name for r in documents.resume_sources(raw())}
        suggested = f"profile:{row['resume']}" if row["resume"] in profiles else (
            f"profile:{next(iter(profiles))}" if profiles else "")
        resume = chosen["resume"]["ref"] if "resume" in chosen else suggested
        resume = "" if resume == documents.NONE else resume
        cover = chosen["cover_letter"]["ref"] if "cover_letter" in chosen else ""
        return {"suggested": suggested, "resume": resume, "cover": cover, "chosen": chosen}

    def render(request: Request, db: Database, name: str, **context) -> HTMLResponse:
        account = gmail_account()
        context.setdefault("use_gmail", use_gmail())
        context.update(
            gmail_account=account,
            gmail_thread=lambda message_id: gmail.thread_url(message_id, account),
            gmail_person=lambda address: gmail.person_url(address, account),
            gmail_drafts_url=f"https://mail.google.com/mail/u/{account or 0}/#drafts",
            nav_followups=len(followups(db)),
            nav_drafts=db.email_status_counts().get("draft", 0),
            nav_applications=len(db.applications("draft")),
            nav_due=len(db.due_emails(to_utc_iso(now()))),
            msg=request.query_params.get("msg", ""),
            err=request.query_params.get("err", ""),
            page=name.removesuffix(".html"),
        )
        return templates.TemplateResponse(request, name, context)

    def person_view(db: Database, contact, job) -> dict:
        """Everything we hold on one person, as links: LinkedIn, their company's site, the posting,
        and the sources of their lead brief if one was written."""
        from .. import leads

        view = {"linkedin": safe_url(contact["linkedin_url"]) if contact is not None else "",
                "website": f"https://{job['company_domain']}" if job is not None and job["company_domain"] else "",
                "posting": safe_url((job["url"] or job["apply_url"]) if job is not None else ""),
                "why": contact["rank_reason"] if contact is not None else "",
                "found_via": contact["found_via"] if contact is not None else "",
                "brief": None, "sources": []}
        if contact is None:
            return view
        path = leads.find_brief_file(leads.leads_dir_for(db_path), contact["id"])
        if path is None:
            return view
        try:
            brief = leads.read_brief(path)
        except (OSError, ValueError):
            return view
        first = next((line.strip() for line in path.read_text(encoding="utf-8").split("\n---", 2)[-1].splitlines()
                      if line.strip() and not line.startswith(("#", "---"))), "")
        summary = re.sub(r"\s*\[S\d+\]", "", re.sub(r"^[-*]\s+|^\d+\.\s+", "", first)).strip()
        view["brief"] = {"contact_id": contact["id"], "summary": summary, "identity": brief.meta.get("identity", "")}
        seen = {view["linkedin"].rstrip("/"), view["website"].rstrip("/"), view["posting"].rstrip("/")}
        for line in brief.section("Sources").splitlines():
            match = leads._SOURCE_LINE.match(line)
            if not match:
                continue
            url = safe_url(match.group(2).strip("<>"))
            label = match.group(3).strip().strip("()") or url
            if url and url.rstrip("/") not in seen:
                view["sources"].append({"id": match.group(1), "url": url, "label": label})
        return view

    def email_or_404(db: Database, email_id: int):
        row = db.email(email_id)
        if row is None:
            raise HTTPException(404, f"No email with id {email_id}")
        return row

    # ---- overview ---------------------------------------------------------------------

    def experiment_table(db: Database) -> list[dict]:
        """Per role (and all roles): each variant's sent, bounced, delivered, replied, callbacks, interviews."""
        results = {(r["role"], r["variant"]): r for r in db.variant_results()}
        table = []
        for role in ROLES + ("all",):
            cells = []
            for variant in VARIANTS:
                rows = [r for (ro, va), r in results.items() if va == variant and (role == "all" or ro == role)]
                sent = sum(r["sent"] for r in rows)
                bounced = sum(r["bounced"] or 0 for r in rows)
                cells.append({"sent": sent, "bounced": bounced, "delivered": sent - bounced,
                              "replied": sum(r["replied"] or 0 for r in rows),
                              "callbacks": sum(r["callbacks"] or 0 for r in rows),
                              "interviews": sum(r["interviews"] or 0 for r in rows)})
            if role == "all" or any(c["sent"] for c in cells):
                table.append({"role": role, "cells": cells})
        return table

    @app.get("/", response_class=HTMLResponse)
    def overview(request: Request, db: Database = Depends(get_db)):
        counts = db.outreach_counts()
        statuses = db.email_status_counts()
        table = experiment_table(db)
        month_start = now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        this_month = {(r["service"], r["action"]): r for r in db.usage_summary(to_utc_iso(month_start))}
        usage = [{"service": r["service"], "action": r["action"], "calls": r["calls"], "credits": r["credits"] or 0,
                  "month_calls": this_month.get((r["service"], r["action"]), {"calls": 0})["calls"],
                  "month_credits": (this_month[(r["service"], r["action"])]["credits"] or 0)
                  if (r["service"], r["action"]) in this_month else 0}
                 for r in db.usage_summary()]
        waiting = db.approved_unsent()
        return render(request, db, "overview.html", counts=counts, statuses=statuses, table=table, usage=usage,
                      waiting=waiting, settings=settings(), app_counts=db.application_counts(),
                      **overview_charts(db, counts, statuses, table))

    def overview_charts(db: Database, counts: Mapping, statuses: Mapping, table: list) -> dict:
        approved_ever = sum(statuses.get(s, 0) for s in ("approved", "sending", "sent", "failed", "in_drafts"))
        stages = [("Jobs found", counts["jobs"]), ("Scored for fit", counts["jobs_scored"]),
                  ("Contacts with an address", counts["contacts_with_address"]),
                  ("Emails drafted", sum(statuses.values())), ("Approved", approved_ever),
                  ("Sent", counts["sent"]), ("Replied", counts["replied"]),
                  ("Callback or interview", counts["callbacks"])]
        sent_times = [parsed for (at,) in db.conn.execute(
            "SELECT sent_at FROM emails WHERE status = 'sent' AND sent_at IS NOT NULL") if (parsed := as_local(at))]
        # When each sent email was first answered: a reply found in the inbox, or an outcome set by hand.
        reply_times = [parsed for (at,) in db.conn.execute(
            "SELECT MIN(v.at) FROM email_events v JOIN emails e ON e.id = v.email_id WHERE e.status = 'sent' AND "
            "(v.kind = 'reply' OR (v.kind = 'outcome' AND (v.note LIKE 'replied%' OR v.note LIKE 'callback%' OR "
            "v.note LIKE 'interview%' OR v.note LIKE 'not_interested%'))) GROUP BY v.email_id") if (parsed := as_local(at))]
        weeks = charts.weeks_of(sent_times, reply_times, now().date())
        rows, by_role = [], {}
        for line in table:
            arms = [charts.Arm(v, c["replied"], c["delivered"]) for v, c in zip(VARIANTS, line["cells"])]
            label = "All roles" if line["role"] == "all" else ROLE_LABELS.get(line["role"], line["role"])
            rows.append((label, arms))
            by_role[line["role"]] = arms
        late, early = by_role.get("all", [charts.Arm(v, 0, 0) for v in VARIANTS])
        return {"funnel_svg": charts.funnel(stages), "funnel_rows": stages,
                "weekly_svg": charts.weekly_columns(weeks), "weeks": weeks,
                "ab_svg": charts.interval_chart(rows, list(VARIANTS)), "ab_rows": rows,
                "ab_verdict": charts.experiment_verdict(late, early), "wilson": charts.wilson}

    # ---- campaign: the A/B test of email versions --------------------------------------

    @app.get("/campaign", response_class=HTMLResponse)
    def campaign(request: Request, db: Database = Depends(get_db)):
        raw_outreach = raw().get("outreach")
        try:
            outreach = OutreachSettings.model_validate(raw_outreach if isinstance(raw_outreach, Mapping) else {})
        except ValueError:
            outreach = OutreachSettings()
        raw_sender = raw().get("sender")
        try:
            sender = SenderSettings.model_validate(raw_sender if isinstance(raw_sender, Mapping) else {})
        except ValueError:
            sender = SenderSettings()
        disclosure = outreach.disclosure.strip()
        if disclosure and sender.process_url:
            disclosure += f" The code is at {sender.process_url}"
        fixed = {"disclosure": disclosure,
                 "closing": f"{outreach.closing.strip()} {drafting.contact_line(sender)}".strip(),
                 "opt_out": outreach.opt_out.strip()}
        by_status: dict[str, dict[str, int]] = {v: {} for v in VARIANTS}
        for row in db.conn.execute("SELECT variant, status, COUNT(*) AS n FROM emails GROUP BY variant, status"):
            by_status.setdefault(row["variant"], {})[row["status"]] = row["n"]
        examples = {}
        for v in VARIANTS:
            found = db.conn.execute("SELECT id FROM emails WHERE variant = ? AND status != 'rejected' "
                                    "ORDER BY id DESC LIMIT 1", (v,)).fetchone()
            examples[v] = found["id"] if found else None
        table = experiment_table(db)
        layouts = {v: [(block, fixed.get(block, "")) for block in LAYOUTS[v]] for v in VARIANTS}
        return render(request, db, "campaign.html", outreach=outreach, layouts=layouts, by_status=by_status,
                      examples=examples, table=table, active=set(outreach.variants),
                      **{k: v for k, v in overview_charts(db, db.outreach_counts(), db.email_status_counts(),
                                                           table).items() if k.startswith("ab_")})

    # ---- jobs -------------------------------------------------------------------------

    @app.get("/jobs", response_class=HTMLResponse)
    def jobs(request: Request, min_score: str = "", status: str = "", company: str = "",
             db: Database = Depends(get_db)):
        score = int(min_score) if min_score.strip().isdigit() else None
        rows = db.job_rows(min_score=score, status=status or None, company=company or None)
        return render(request, db, "jobs.html", rows=rows, min_score=min_score, status=status,
                      statuses=db.job_statuses(), company=company, companies=db.job_companies())

    @app.get("/jobs/{job_id}", response_class=HTMLResponse)
    def job(request: Request, job_id: int, db: Database = Depends(get_db)):
        row = db.job(job_id)
        if row is None:
            raise HTTPException(404, f"No job with id {job_id}")
        stored = db.analysis_row(job_id)
        analysis = read_analysis(stored["analysis_json"] if stored else None)
        letters = [d for d in documents.listing(db, "cover_letter") if d["job_id"] == job_id]
        return render(request, db, "job.html", job=row, stored=stored, analysis=analysis, letters=letters,
                      contacts=db.contacts(job_id), emails=db.emails_for_job(job_id),
                      application=db.live_application_for_job(job_id), APP_STATUS=packets.STATUS_LABELS)

    # ---- review queue -----------------------------------------------------------------

    @app.get("/review", response_class=HTMLResponse)
    def review(request: Request, company: str = "", db: Database = Depends(get_db)):
        cards = []
        drafts = db.emails("draft")
        packets_by_job: dict[int, dict | None] = {}

        def application_view(job_id: int) -> dict | None:
            """The job's live packet for the card's apply strip, read once per job."""
            if job_id not in packets_by_job:
                app_row = db.live_application_for_job(job_id)
                view = None
                if app_row is not None:
                    try:
                        left = len(packets.load_packet(app_row).needs_you())
                    except ValueError:
                        left = None
                    view = {"row": app_row, "left": left, "label": packets.STATUS_LABELS.get(app_row["status"],
                                                                                               app_row["status"])}
                packets_by_job[job_id] = view
            return packets_by_job[job_id]
        companies = sorted({r["company"] for r in drafts}, key=str.lower)
        company_counts = {name: sum(1 for r in drafts if r["company"] == name) for name in companies}
        for row in drafts:
            if company and row["company"] != company:
                continue
            subject, body, problem = draft_text(row)
            contact = db.conn.execute("SELECT * FROM contacts WHERE id = ?", (row["contact_id"],)).fetchone()
            cards.append({"row": row, "subject": subject, "body": body, "problem": problem, "contact": contact,
                          "person": person_view(db, contact, db.job(row["job_id"])),
                          "fingerprint": file_fingerprint(row), "attach": attachment_view(db, row),
                          "application": application_view(row["job_id"]),
                          "also": [j for j in (db.job(i) for i in json.loads(row["also_jobs"] or "[]")) if j]
                          if "also_jobs" in row.keys() else [],
                          "warnings": read_json_list(row["warnings"]), "evidence": read_json_list(row["evidence"])})
        current = settings()
        return render(request, db, "review.html", cards=cards, resume_options=resume_options(db),
                      company=company, company_counts=company_counts, total_drafts=len(drafts),
                      cover_options=documents.listing(db, "cover_letter"), waiting=db.approved_unsent(),
                      suggested=picker_value(next_send_slot(current.send_hours, now())), settings=current)

    @app.get("/leads/{contact_id}", response_class=HTMLResponse)
    def lead_brief(request: Request, contact_id: int, db: Database = Depends(get_db)):
        from .. import leads

        contact = db.conn.execute("SELECT c.*, j.company, j.title AS job_title FROM contacts c "
                                  "JOIN jobs j ON j.id = c.job_id WHERE c.id = ?", (contact_id,)).fetchone()
        if contact is None:
            raise HTTPException(404, f"No contact with id {contact_id}")
        path = leads.find_brief_file(leads.leads_dir_for(db_path), contact_id)
        if path is None:
            raise HTTPException(404, f"No lead brief for contact {contact_id}")
        text = path.read_text(encoding="utf-8")
        body = text.split("\n---", 2)[-1] if text.startswith("---") else text
        body = re.sub(r"(?<![(\[])(https?://[^\s)<>\]]+)", r"[\1](\1)", body)  # bare links become clickable
        return render(request, db, "lead.html", contact=contact, brief_html=Markup(documents.to_html(body)),
                      person=person_view(db, contact, db.job(contact["job_id"])), path=str(path))

    @app.post("/emails/{email_id}/decide")
    def decide(email_id: int, action: str = Form(...), subject: str = Form(""), body: str = Form(""),
               checked: str = Form(""), schedule_at: str = Form(""), file_hash: str = Form(""),
               attachments_form: str = Form(""), attach_resume: str = Form(""), attach_cover: str = Form(""),
               db: Database = Depends(get_db)):
        row = email_or_404(db, email_id)
        anchor = f"email-{email_id}"
        if row["status"] != "draft":
            return redirect("/review", err=f"Email {email_id} is already {row['status']}.")
        if action not in ("save", "approve", "schedule"):
            return redirect("/review", err=f"Unknown action {action!r}.", anchor=anchor)
        when = None
        if action == "schedule":
            if not schedule_at.strip():
                return redirect("/review", err="Pick a date and time to schedule it.", anchor=anchor)
            try:
                when = parse_picker(schedule_at)
            except ValueError as exc:
                return redirect("/review", err=str(exc), anchor=anchor)
        try:
            save_draft(db, row, subject, body, expected=file_hash)
        except ValueError as exc:
            return redirect("/review", err=f"Not saved: {exc}", anchor=anchor)
        if attachments_form:  # the card had the attachment pickers; absent on older forms
            try:
                documents.choose(db, raw(), email_id, "resume", attach_resume)
                documents.choose(db, raw(), email_id, "cover_letter", attach_cover)
            except ValueError as exc:
                return redirect("/review", err=f"Attachments not saved: {exc}", anchor=anchor)
        if action == "save":
            return redirect("/review", msg=f"Saved draft {email_id} (file and database).", anchor=anchor)
        if read_json_list(row["warnings"]) and not checked:
            return redirect("/review", err=f"Draft {email_id} has warnings: tick \"I've checked these\" to approve "
                                           "it. Your edits were saved.", anchor=anchor)
        problems = documents.finalize(db, raw(), email_id, settings().from_name, attachments_dir)
        if problems:
            return redirect("/review", err="Not approved, the attachments are not ready: " + "; ".join(problems),
                            anchor=anchor)
        try:
            drafting.approve(db, email_id, checked=bool(checked))
        except drafting.NeedsCheck:
            return redirect("/review", err=f"Draft {email_id} has warnings: tick \"I've checked these\" to approve "
                                           "it. Your edits were saved.", anchor=anchor)
        except ValueError as exc:
            return redirect("/review", err=f"Not approved: {exc}", anchor=anchor)
        db.add_event(email_id, "approved", "warnings checked" if checked and read_json_list(row["warnings"]) else "")
        if when is not None:
            db.schedule_email(email_id, to_utc_iso(when))
            db.add_event(email_id, "scheduled", f"for {when:%a %d %b %Y, %H:%M} local time")
            return redirect("/review", msg=f"Approved draft {email_id}, to send from {when:%a %d %b, %H:%M}. "
                                           "Nothing has been sent yet.")
        return redirect("/review", msg=f"Approved draft {email_id}. It goes at the next send run inside the "
                                       "sending window; nothing has been sent yet.")

    @app.post("/emails/{email_id}/reject")
    def reject(email_id: int, back: str = Form("review"), db: Database = Depends(get_db)):
        row = email_or_404(db, email_id)
        target = f"/emails/{email_id}" if back == "email" else "/review"
        try:
            if row["status"] == "failed":
                db.decide_email(email_id, "rejected")
            else:
                drafting.reject(db, email_id)
        except ValueError as exc:
            return redirect(target, err=f"Not rejected: {exc}")
        db.add_event(email_id, "rejected")
        return redirect(target, msg=f"Rejected email {email_id}.")

    @app.post("/emails/{email_id}/schedule")
    def reschedule(email_id: int, schedule_at: str = Form(""), back: str = Form("review"),
                   db: Database = Depends(get_db)):
        row = email_or_404(db, email_id)
        target = f"/emails/{email_id}" if back == "email" else "/review"
        if row["status"] != "approved":
            return redirect(target, err=f"Email {email_id} is {row['status']}; only approved emails are scheduled.")
        if not schedule_at.strip():
            db.schedule_email(email_id, None)
            db.add_event(email_id, "scheduled", "at the next send run")
            return redirect(target, msg=f"Email {email_id} goes at the next send run.")
        try:
            when = parse_picker(schedule_at)
        except ValueError as exc:
            return redirect(target, err=str(exc))
        db.schedule_email(email_id, to_utc_iso(when))
        db.add_event(email_id, "scheduled", f"for {when:%a %d %b %Y, %H:%M} local time")
        return redirect(target, msg=f"Email {email_id} scheduled for {when:%a %d %b, %H:%M}.")

    @app.post("/emails/{email_id}/unapprove")
    def unapprove(email_id: int, db: Database = Depends(get_db)):
        row = email_or_404(db, email_id)
        if row["status"] != "approved" or row["sent_at"]:
            return redirect("/review", err=f"Email {email_id} is {row['status']}, not approved.")
        db.decide_email(email_id, "draft")
        db.schedule_email(email_id, None)
        db.add_event(email_id, "unapproved", "back to draft")
        return redirect("/review", msg=f"Email {email_id} is a draft again.", anchor=f"email-{email_id}")

    @app.post("/emails/{email_id}/retry")
    def retry(email_id: int, db: Database = Depends(get_db)):
        email_or_404(db, email_id)
        if db.retry_failed(email_id):
            return redirect(f"/emails/{email_id}", msg="Back in the send queue. It goes at the next send run.")
        return redirect(f"/emails/{email_id}", err="Only a failed, unsent email can be retried.")

    @app.post("/emails/{email_id}/resolve")
    def resolve(email_id: int, sent: str = Form(...), db: Database = Depends(get_db)):
        email_or_404(db, email_id)
        if not db.resolve_sending(email_id, was_sent=sent == "1"):
            return redirect(f"/emails/{email_id}", err="Only an email left 'sending' can be settled this way.")
        if sent == "1":
            return redirect(f"/emails/{email_id}", msg="Marked sent. Set an outcome when you hear back.")
        return redirect(f"/emails/{email_id}", msg="Marked failed. Retry it if you want it sent.")

    # ---- application packets ------------------------------------------------------------
    # Where packets are reviewed: every field is edited here, and approving only marks a packet
    # ready for the user to submit by hand on the real form. Nothing here submits an application
    # or contacts the job board at all.

    def application_or_404(db: Database, app_id: int):
        row = db.application(app_id)
        if row is None:
            raise HTTPException(404, f"No application packet with id {app_id}")
        return row

    @app.get("/applications", response_class=HTMLResponse)
    def applications(request: Request, db: Database = Depends(get_db)):
        groups = {status: [] for status in ("draft", "approved", "submitted", "rejected")}
        for row in db.applications():
            try:
                packet = packets.load_packet(row)
            except ValueError:
                packet = None
            groups.setdefault(row["status"], []).append({"row": row, "packet": packet})
        return render(request, db, "applications.html", groups=groups, STATUS_LABELS=packets.STATUS_LABELS)

    @app.get("/applications/{app_id}", response_class=HTMLResponse)
    def application_page(request: Request, app_id: int, db: Database = Depends(get_db)):
        row = application_or_404(db, app_id)
        packet = packets.load_packet(row)
        return render(request, db, "application.html", row=row, packet=packet, warnings=packet.all_warnings(),
                      needs=packet.needs_you(), counts=packet.counts(), SOURCE_LABELS=SOURCE_LABELS,
                      STATUS_LABELS=packets.STATUS_LABELS, today=now().strftime("%Y-%m-%d"))

    @app.post("/applications/{app_id}/decide")
    async def application_decide(request: Request, app_id: int):
        # The field names depend on the packet, so the form is read here; the connection is opened in
        # this thread too (SQLite connections stay in the thread that made them).
        form = await request.form()
        db = Database(db_path)
        try:
            return decide_packet(db, app_id, form)
        finally:
            db.close()

    def decide_packet(db: Database, app_id: int, form) -> RedirectResponse:
        row = application_or_404(db, app_id)
        target = f"/applications/{app_id}"
        if row["status"] != "draft":
            return redirect(target, err=f"Packet {app_id} is {packets.STATUS_LABELS[row['status']]}; only a packet "
                                        "that needs review can be edited.")
        action = str(form.get("action", ""))
        if action not in ("save", "approve"):
            return redirect(target, err=f"Unknown action {action!r}.")
        packet = packets.load_packet(row)
        edits: dict[str, object] = {}
        for index, answer in enumerate(packet.answers):
            name = f"f{index}"
            if answer.field.kind == "multi_select":
                if f"{name}__present" in form:
                    edits[answer.field.key] = [str(v) for v in form.getlist(name)]
            elif name in form:
                edits[answer.field.key] = str(form.get(name))
        resume = form.get("resume_file")
        try:
            changed = packets.apply_edits(packet, edits, str(resume) if resume is not None else None)
            packets.save_packet(db, row, packet)
        except ValueError as exc:
            return redirect(target, err=f"Not saved: {exc}")
        if action == "save":
            return redirect(target, msg=f"Saved packet {app_id} ({changed} change{'' if changed == 1 else 's'}).")
        try:
            packets.approve(db, app_id, checked=bool(form.get("checked")))
        except packets.NeedsCheck:
            return redirect(target, err="This packet has warnings or fields left for you: tick \"I've checked these\" "
                                        "to approve it. Your edits were saved.")
        except ValueError as exc:
            return redirect(target, err=f"Not approved: {exc}")
        return redirect(target, msg=f"Packet {app_id} is ready for you to submit by hand on the real form. "
                                    "Nothing has been submitted.")

    @app.post("/applications/{app_id}/reject")
    def application_reject(app_id: int, db: Database = Depends(get_db)):
        application_or_404(db, app_id)
        try:
            packets.reject(db, app_id)
        except ValueError as exc:
            return redirect(f"/applications/{app_id}", err=f"Not rejected: {exc}")
        return redirect("/applications", msg=f"Rejected packet {app_id}.")

    @app.post("/applications/{app_id}/unapprove")
    def application_unapprove(app_id: int, db: Database = Depends(get_db)):
        application_or_404(db, app_id)
        try:
            packets.unapprove(db, app_id)
        except ValueError as exc:
            return redirect(f"/applications/{app_id}", err=str(exc))
        return redirect(f"/applications/{app_id}", msg=f"Packet {app_id} needs review again.")

    def back_to(back: str, email_id: int, fallback: str) -> tuple[str, str | None]:
        """Where a button on a review card returns: the card itself, or the given page."""
        if back == "review":
            return "/review", (f"email-{email_id}" if email_id else None)
        return fallback, None

    @app.post("/applications/{app_id}/fill")
    def application_fill(app_id: int, back: str = Form(""), email_id: int = Form(0),
                         db: Database = Depends(get_db)):
        row = application_or_404(db, app_id)
        target, anchor = back_to(back, email_id, f"/applications/{app_id}")
        if row["status"] in ("submitted", "rejected"):
            return redirect(target, err=f"Packet {app_id} is {row['status']}.", anchor=anchor)
        if not safe_url(row["apply_url"]):
            return redirect(target, err="This packet has no link to the real form.", anchor=anchor)
        try:
            fill(app_id)
        except Exception as exc:  # no browser, no Playwright: say so on the page
            return redirect(target, err=f"Could not open the browser: {exc}", anchor=anchor)
        return redirect(target, msg="Opening the real form in a new browser window: it appears in a few seconds, "
                        "with a panel on the right that follows the filling (about 10 to 20 seconds). Nothing will be "
                        "submitted: check it, answer what is left, and press Submit yourself.",
                        anchor=anchor)

    @app.post("/jobs/{job_id}/apply")
    def job_build_packet(job_id: int, back: str = Form(""), email_id: int = Form(0),
                         db: Database = Depends(get_db)):
        if db.job(job_id) is None:
            raise HTTPException(404, f"No job with id {job_id}")
        target, anchor = back_to(back, email_id, f"/jobs/{job_id}")
        existing = db.live_application_for_job(job_id)
        if existing is not None:
            return redirect(target, err=f"Job {job_id} already has packet #{existing['id']}.", anchor=anchor)
        try:
            log = build(job_id)
        except Exception as exc:
            return redirect(target, err=f"Could not start building the packet: {exc}", anchor=anchor)
        return redirect(target, msg=f"Preparing the application for job {job_id} in the background: it reads the "
                        f"form from the job board and fills in what it can. Reload in a minute or two (progress: "
                        f"{log}). Nothing is submitted.", anchor=anchor)

    @app.post("/applications/{app_id}/submitted")
    def application_submitted(app_id: int, submitted_on: str = Form(""), db: Database = Depends(get_db)):
        application_or_404(db, app_id)
        when = None
        if submitted_on.strip():
            try:
                day = datetime.strptime(submitted_on.strip(), "%Y-%m-%d")
            except ValueError:
                return redirect(f"/applications/{app_id}", err=f"{submitted_on!r} is not a date.")
            moment = now()
            stamp = day.replace(hour=moment.hour, minute=moment.minute) if day.date() == moment.date() \
                else day.replace(hour=12)
            when = to_utc_iso(stamp.astimezone())
        try:
            packets.mark_submitted(db, app_id, when)
        except ValueError as exc:
            return redirect(f"/applications/{app_id}", err=str(exc))
        return redirect(f"/applications/{app_id}", msg=f"Recorded packet {app_id} as submitted by hand.")

    # ---- sent log and one email -------------------------------------------------------

    @app.get("/sent", response_class=HTMLResponse)
    def sent(request: Request, db: Database = Depends(get_db)):
        return render(request, db, "sent.html", rows=db.outreach_log())

    @app.get("/emails/{email_id}", response_class=HTMLResponse)
    def email_page(request: Request, email_id: int, db: Database = Depends(get_db)):
        row = email_or_404(db, email_id)
        timeline = [{"kind": "drafted", "at": row["created_at"], "note": f"by {row['model']}"}]
        events = [dict(e) for e in db.events(email_id)]
        kinds = {e["kind"] for e in events}
        if row["decided_at"] and row["status"] in ("approved", "sending", "sent", "failed") and "approved" not in kinds:
            timeline.append({"kind": "approved", "at": row["decided_at"], "note": ""})
        if row["decided_at"] and row["status"] == "rejected" and "rejected" not in kinds:
            timeline.append({"kind": "rejected", "at": row["decided_at"], "note": ""})
        if row["sent_at"] and "sent" not in kinds:
            timeline.append({"kind": "sent", "at": row["sent_at"], "note": row["message_id"]})
        timeline = sorted(timeline + events, key=lambda e: e["at"] or "")
        subject, body, problem = draft_text(row) if row["status"] == "draft" else (row["subject"], row["body"], "")
        return render(request, db, "email.html", row=row, timeline=timeline, subject=subject, body=body,
                      attachments=documents.choices(db, email_id),
                      problem=problem, warnings=read_json_list(row["warnings"]),
                      evidence=read_json_list(row["evidence"]),
                      suggested=picker_value(next_send_slot(settings().send_hours, now())))

    @app.post("/emails/{email_id}/outcome")
    def outcome(email_id: int, outcome: str = Form(""), note: str = Form(""), db: Database = Depends(get_db)):
        row = email_or_404(db, email_id)
        if row["status"] != "sent":
            return redirect(f"/emails/{email_id}", err="Outcomes are for emails that were sent.")
        try:
            db.set_outcome(email_id, outcome, note.strip())
        except ValueError as exc:
            return redirect(f"/emails/{email_id}", err=str(exc))
        label = OUTCOME_LABELS.get(outcome, "cleared")
        return redirect(f"/emails/{email_id}", msg=f"Outcome set: {label}.")

    @app.post("/emails/{email_id}/note")
    def note(email_id: int, note: str = Form(""), db: Database = Depends(get_db)):
        email_or_404(db, email_id)
        if not note.strip():
            return redirect(f"/emails/{email_id}", err="The note is empty.")
        db.add_event(email_id, "note", note.strip())
        return redirect(f"/emails/{email_id}", msg="Note added.")

    # ---- sending ----------------------------------------------------------------------

    @app.get("/send", response_class=HTMLResponse)
    def send_page(request: Request, db: Database = Depends(get_db)):
        current, moment = settings(), now()
        day_start = moment.replace(hour=0, minute=0, second=0, microsecond=0)
        return render(request, db, "send.html", settings=current, report=None, in_drafts=db.emails_in_drafts(),
                      due=db.due_emails(to_utc_iso(moment)), waiting=db.approved_unsent(),
                      sent_today=db.sent_count_since(to_utc_iso(day_start)),
                      in_window=current.send_hours.allows(moment), missing=mail_server().missing()
                      if mailer_factory is None else [])

    @app.post("/send", response_class=HTMLResponse)
    def send_now(request: Request, dry_run: str = Form(""), db: Database = Depends(get_db)):
        current, moment = settings(), now()
        report = send_due(db, current, mailer(), now=moment, dry_run=bool(dry_run))
        day_start = moment.replace(hour=0, minute=0, second=0, microsecond=0)
        return render(request, db, "send.html", settings=current, report=report, in_drafts=db.emails_in_drafts(),
                      due=db.due_emails(to_utc_iso(moment)), waiting=db.approved_unsent(),
                      sent_today=db.sent_count_since(to_utc_iso(day_start)),
                      in_window=current.send_hours.allows(moment), missing=mail_server().missing()
                      if mailer_factory is None else [])

    # ---- Gmail -------------------------------------------------------------------------

    def gmail_back(back: str, email_id: int | None = None) -> str:
        return f"/emails/{email_id}" if back == "email" and email_id else "/send"

    @app.post("/emails/{email_id}/gmail-draft")
    def gmail_draft(email_id: int, back: str = Form("email"), db: Database = Depends(get_db)):
        email_or_404(db, email_id)
        report = gmail.save_to_drafts(db, settings(), imap(), [email_id])
        target = gmail_back(back, email_id)
        if report.saved:
            return redirect(target, msg="Saved to Gmail Drafts. Send it from Gmail; Sync with Gmail records it as sent.")
        reasons = [r for _, r in report.skipped] + report.notes
        return redirect(target, err="Not saved to Gmail Drafts: " + ("; ".join(reasons) or "unknown reason"))

    @app.post("/gmail/drafts")
    def gmail_drafts_all(db: Database = Depends(get_db)):
        ids = [row["id"] for row in db.approved_unsent()]
        if not ids:
            return redirect("/send", err="Nothing approved is waiting.")
        report = gmail.save_to_drafts(db, settings(), imap(), ids)
        detail = "; ".join([f"#{i}: {r}" for i, r in report.skipped] + report.notes)
        if report.saved:
            return redirect("/send", msg=report.summary() + (f" ({detail})" if detail else ""))
        return redirect("/send", err="Nothing saved to Gmail Drafts: " + (detail or "unknown reason"))

    @app.post("/emails/{email_id}/drafts-back")
    def drafts_back(email_id: int, db: Database = Depends(get_db)):
        email_or_404(db, email_id)
        if db.drafts_back_to_queue(email_id):
            return redirect(f"/emails/{email_id}", msg="Back in the send queue. Delete the copy in Gmail Drafts "
                                                     "yourself, or it may be sent twice.")
        return redirect(f"/emails/{email_id}", err="Only an email waiting in Gmail Drafts can go back to the queue.")

    @app.post("/gmail/sync")
    def gmail_sync(back: str = Form("/sent"), db: Database = Depends(get_db)):
        target = back if back in ("/sent", "/send", "/followups", "/") else "/sent"
        sent = gmail.sync_sent(db, imap(), now=now())
        replies = check_replies(db, imap(), now=now())
        notes = [n for n in sent.notes + replies.notes if not n.startswith("No emails are waiting")]
        msg = (f"Gmail synced: {len(sent.marked_sent)} sent from Gmail recorded, "
               f"{replies.recorded} new repl{'y' if replies.recorded == 1 else 'ies'}.")
        return redirect(target, msg=msg, err="; ".join(notes))

    @app.get("/sent.csv")
    def sent_csv(db: Database = Depends(get_db)):
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["id", "sent_at", "name", "email", "role", "company", "job", "variant", "status", "outcome",
                         "message_id"])
        for e in db.outreach_log():
            writer.writerow([csv_safe(v) for v in (e["id"], e["sent_at"] or "", e["contact_name"], e["to_email"],
                                                  e["contact_role"], e["company"], e["job_title"], e["variant"],
                                                  e["status"], e["outcome"], e["message_id"])])
        return Response(out.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="job-hunter-sent.csv"'})

    # ---- documents: resumes and cover letters ---------------------------------------------

    def pdf_response(data: bytes, filename: str) -> Response:
        safe = "".join(ch for ch in filename if ch.isalnum() or ch in " ._-") or "document.pdf"
        return Response(data, media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="{safe}"'})

    @app.get("/documents", response_class=HTMLResponse)
    def documents_page(request: Request, db: Database = Depends(get_db)):
        return render(request, db, "documents.html", sources=documents.resume_sources(raw()),
                      resumes=documents.listing(db, "resume"), covers=documents.listing(db, "cover_letter"))

    @app.get("/documents/new", response_class=HTMLResponse)
    def document_new(request: Request, kind: str = "resume", base: str = "", email: int | None = None,
                     start: str = "", db: Database = Depends(get_db)):
        if kind not in documents.KINDS:
            raise HTTPException(404, "Unknown kind of document")
        row = db.email(email) if email else None
        text, name, problem = "", "", ""
        if base:
            try:
                base_name, text = documents.source_text(db, raw(), base)
                name = documents.version_name(db, base_name + (f" {row['company']}" if row and kind == "resume" else ""))
            except ValueError as exc:
                problem = str(exc)
        elif kind == "cover_letter":
            sender = (raw().get("sender") if isinstance(raw().get("sender"), Mapping) else {}) or {}
            text = documents.cover_letter_template(sender, row["contact_name"] if row else "",
                                                   row["company"] if row else "<Company>",
                                                   row["job_title"] if row else "<Role>", now().date())
            name = f"Cover letter · {row['company']}" if row else "Cover letter (base)"
        if not name:
            name = documents.version_name(db, "Resume")
        return render(request, db, "document_edit.html", kind=kind, base=base, email=row, text=text, doc_name=name,
                      problem=problem, bases=documents.listing(db, kind), sources=documents.resume_sources(raw()),
                      start=start)

    @app.post("/documents")
    def document_create(kind: str = Form(...), name: str = Form(""), markdown: str = Form(""), base: str = Form(""),
                        email: str = Form(""), job_specific: str = Form(""), db: Database = Depends(get_db)):
        row = db.email(int(email)) if email.isdigit() else None
        job_id = row["job_id"] if row and (kind == "cover_letter" or job_specific) else None
        base_doc = documents.get(db, int(base[4:])) if base.startswith("doc:") and base[4:].isdigit() else None
        if job_id is None and base_doc is not None and kind == "cover_letter":
            job_id = base_doc["job_id"]  # an edit of a job's letter stays that job's letter
        extra = {}
        if kind == "cover_letter":
            extra = letter_checks(db, markdown, job_id, base_doc)
        try:
            doc_id = documents.create(db, kind, name, markdown, based_on=base, job_id=job_id, **extra)
        except ValueError as exc:
            return redirect("/documents", err=str(exc))
        if row is not None and row["status"] == "draft":
            documents.choose(db, raw(), row["id"], kind, f"doc:{doc_id}")
            return redirect("/review", msg=f"Saved \"{name}\" and chose it for draft {row['id']}.",
                            anchor=f"email-{row['id']}")
        return redirect(f"/documents/{doc_id}", msg="Saved.")

    def writer() -> tuple:
        if writer_factory is not None:
            return writer_factory()
        from ..config import Config
        from ..llm import build_backend

        config = Config.model_validate(raw())
        return build_backend(config.llm), (config.llm.draft_model or config.llm.parse_model)

    @app.post("/jobs/{job_id}/cover-letter")
    def write_letter(job_id: int, contact_id: str = Form(""), email: str = Form(""), db: Database = Depends(get_db)):
        """Have the model write this job's cover letter, store it as a draft, and open it."""
        from .. import cover_letters
        from ..llm import LLMError

        if db.job(job_id) is None:
            raise HTTPException(404, f"No job with id {job_id}")
        row = db.email(int(email)) if email.isdigit() else None
        cid = int(contact_id) if contact_id.isdigit() else (row["contact_id"] if row else None)
        back = f"/jobs/{job_id}" if row is None else f"/review#email-{row['id']}"
        try:
            material = cover_letters.gather(db, raw(), job_id, cid)
            if not material.resume:
                return redirect(back, err="Not written: " + material.notes[0])
            backend, model = writer()
            source = documents.resume_named(raw(), material.resume_name)
            letter = cover_letters.write_cover_letter(backend, model, material, raw(), today=now().date(),
                                                      self_title=source.title if source else "")
        except LLMError as exc:
            return redirect(back, err=f"The model could not write it: {exc}")
        except Exception as exc:  # noqa: BLE001 - a bad config or a stopped model server is shown, not raised
            return redirect(back, err=f"Could not write the cover letter: {type(exc).__name__}: {exc}")
        job = db.job(job_id)
        name = f"Cover letter · {job['company']}"
        if documents.latest_cover_letter(db, job_id, approved_only=False) is not None:
            name = documents.version_name(db, name)
        doc_id = documents.create(db, "cover_letter", name, letter.markdown, based_on="model", job_id=job_id, warnings=letter.warnings,
                                  sources=letter.sources, evidence=letter.evidence)
        if row is not None and row["status"] == "draft":
            documents.choose(db, raw(), row["id"], "cover_letter", f"doc:{doc_id}")
        notes = " ".join(letter.notes)
        return redirect(f"/documents/{doc_id}", msg="Written by the local model. Read it, edit it if needed, then "
                                                    "approve it below." + (f" Note: {notes}" if notes else ""))

    @app.post("/documents/{doc_id}/approve")
    def approve_document(doc_id: int, checked: str = Form(""), db: Database = Depends(get_db)):
        try:
            documents.approve(db, doc_id, checked=bool(checked))
        except documents.NeedsCheck:
            return redirect(f"/documents/{doc_id}", err="This letter has points to check: tick \"I've checked these\" "
                                                        "to approve it.")
        except ValueError as exc:
            return redirect("/documents", err=str(exc))
        return redirect(f"/documents/{doc_id}", msg="Approved. It can now be attached to emails and used in "
                                                    "applications.")

    @app.post("/documents/preview", response_class=HTMLResponse)
    def document_preview(markdown: str = Form("")):
        return HTMLResponse(documents.to_html(markdown))

    @app.get("/documents/pdf")
    def document_pdf(ref: str, db: Database = Depends(get_db)):
        try:
            data, name = documents.pdf_for(db, raw(), ref)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from None
        return pdf_response(data, f"{name}.pdf")

    @app.get("/documents/{doc_id}", response_class=HTMLResponse)
    def document_view(request: Request, doc_id: int, db: Database = Depends(get_db)):
        doc = documents.get(db, doc_id)
        if doc is None:
            raise HTTPException(404, f"No document {doc_id}")
        used = db.conn.execute(
            "SELECT a.email_id, e.status, c.name AS contact_name, j.company FROM email_attachments a "
            "JOIN emails e ON e.id = a.email_id JOIN contacts c ON c.id = e.contact_id JOIN jobs j ON j.id = e.job_id "
            "WHERE a.ref = ? ORDER BY a.email_id", (f"doc:{doc_id}",)).fetchall()
        return render(request, db, "document.html", doc=doc, html=Markup(documents.to_html(doc["markdown"])),
                      warnings=documents.json_list(doc["warnings"]), sources=documents.json_list(doc["sources"]),
                      evidence=documents.json_list(doc["evidence"]),
                      job=db.job(doc["job_id"]) if doc["job_id"] else None,
                      base=documents.base_of(db, raw(), doc_id), used=used,
                      base_label=documents.label_for(db, raw(), documents.base_of(db, raw(), doc_id)))

    @app.get("/documents/{doc_id}/diff", response_class=HTMLResponse)
    def document_diff(request: Request, doc_id: int, against: str = "", db: Database = Depends(get_db)):
        doc = documents.get(db, doc_id)
        if doc is None:
            raise HTTPException(404, f"No document {doc_id}")
        against = against or documents.base_of(db, raw(), doc_id)
        lines, counts, problem = [], {}, ""
        if against:
            try:
                _, old = documents.source_text(db, raw(), against)
                lines, counts = documents.diff(old, doc["markdown"])
            except ValueError as exc:
                problem = str(exc)
        options = [(f"profile:{r.name}", f"{r.name} (config.yaml)") for r in documents.resume_sources(raw())] \
            if doc["kind"] == "resume" else []
        options += [(f"doc:{d['id']}", d["name"]) for d in documents.listing(db, doc["kind"]) if d["id"] != doc_id]
        return render(request, db, "diff.html", doc=doc, against=against, lines=lines, counts=counts,
                      problem=problem, options=options, against_label=documents.label_for(db, raw(), against))

    @app.get("/emails/{email_id}/attachments/{kind}.pdf")
    def email_attachment(email_id: int, kind: str, db: Database = Depends(get_db)):
        row = documents.choices(db, email_id).get(kind)
        if row is None or not row["file_path"] or not Path(row["file_path"]).is_file():
            raise HTTPException(404, "No prepared attachment")
        return pdf_response(Path(row["file_path"]).read_bytes(), row["filename"])

    # ---- follow-ups ---------------------------------------------------------------------

    @app.get("/followups", response_class=HTMLResponse)
    def followups_page(request: Request, db: Database = Depends(get_db)):
        moment = now()
        rows = []
        for row in followups(db):
            sent_at = as_local(row["sent_at"])
            rows.append({"row": row, "days": (moment - sent_at).days if sent_at else None})
        return render(request, db, "followups.html", rows=rows, days=follow_up_days())

    @app.post("/emails/{email_id}/followed-up")
    def followed_up(email_id: int, note: str = Form(""), db: Database = Depends(get_db)):
        row = email_or_404(db, email_id)
        if row["status"] != "sent":
            return redirect("/followups", err="Only a sent email can be followed up.")
        db.add_event(email_id, "followed_up", note.strip() or "followed up")
        return redirect("/followups", msg=f"Marked {row['to_email']} as followed up.")

    return app
