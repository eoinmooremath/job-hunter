"""FastAPI app for the local dashboard. Server-rendered with Jinja2; single user, no auth.

`job-hunter serve` binds it to 127.0.0.1 only. Every page opens its own database connection,
so the CLI can run alongside it.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import csv
import hashlib
import imaplib
import io
from typing import Callable, ContextManager, Iterator, Mapping
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import drafting, gmail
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
               gmail_links: bool | None = None) -> FastAPI:
    """Build the dashboard.

    `raw_config` (tests) replaces reading `config_path`; otherwise config.yaml is read again on
    every page, so a change to the sending settings takes effect without a restart.
    `banner` is shown in the side bar on every page (the demo uses it).
    `mailer_factory` (tests) replaces the SMTP connection built from `env` (default: os.environ).
    `imap_factory` (tests, demo) replaces the IMAP connection to Gmail built from `env`.
    `gmail_links` forces the Gmail buttons on or off; by default they show when the account is Gmail.
    """
    app = FastAPI(title="job-hunter", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["local"] = local_time
    templates.env.filters["safe_url"] = safe_url
    templates.env.globals.update(fit_class=fit_class, rate=rate, ROLE_LABELS=ROLE_LABELS,
                                 OUTCOME_LABELS=OUTCOME_LABELS, OUTCOMES=OUTCOMES, ROLES=ROLES, VARIANTS=VARIANTS,
                                 banner=banner, asset_version=asset_version())
    now = clock or local_now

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
            nav_due=len(db.due_emails(to_utc_iso(now()))),
            msg=request.query_params.get("msg", ""),
            err=request.query_params.get("err", ""),
            page=name.removesuffix(".html"),
        )
        return templates.TemplateResponse(request, name, context)

    def email_or_404(db: Database, email_id: int):
        row = db.email(email_id)
        if row is None:
            raise HTTPException(404, f"No email with id {email_id}")
        return row

    # ---- overview ---------------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def overview(request: Request, db: Database = Depends(get_db)):
        counts = db.outreach_counts()
        statuses = db.email_status_counts()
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
        month_start = now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        this_month = {(r["service"], r["action"]): r for r in db.usage_summary(to_utc_iso(month_start))}
        usage = [{"service": r["service"], "action": r["action"], "calls": r["calls"], "credits": r["credits"] or 0,
                  "month_calls": this_month.get((r["service"], r["action"]), {"calls": 0})["calls"],
                  "month_credits": (this_month[(r["service"], r["action"])]["credits"] or 0)
                  if (r["service"], r["action"]) in this_month else 0}
                 for r in db.usage_summary()]
        waiting = db.approved_unsent()
        return render(request, db, "overview.html", counts=counts, statuses=statuses, table=table, usage=usage,
                      waiting=waiting, settings=settings(), **overview_charts(db, counts, statuses, table))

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

    # ---- jobs -------------------------------------------------------------------------

    @app.get("/jobs", response_class=HTMLResponse)
    def jobs(request: Request, min_score: str = "", status: str = "", db: Database = Depends(get_db)):
        score = int(min_score) if min_score.strip().isdigit() else None
        rows = db.job_rows(min_score=score, status=status or None)
        return render(request, db, "jobs.html", rows=rows, min_score=min_score, status=status,
                      statuses=db.job_statuses())

    @app.get("/jobs/{job_id}", response_class=HTMLResponse)
    def job(request: Request, job_id: int, db: Database = Depends(get_db)):
        row = db.job(job_id)
        if row is None:
            raise HTTPException(404, f"No job with id {job_id}")
        stored = db.analysis_row(job_id)
        analysis = read_analysis(stored["analysis_json"] if stored else None)
        return render(request, db, "job.html", job=row, stored=stored, analysis=analysis,
                      contacts=db.contacts(job_id), emails=db.emails_for_job(job_id))

    # ---- review queue -----------------------------------------------------------------

    @app.get("/review", response_class=HTMLResponse)
    def review(request: Request, db: Database = Depends(get_db)):
        cards = []
        for row in db.emails("draft"):
            subject, body, problem = draft_text(row)
            contact = db.conn.execute("SELECT * FROM contacts WHERE id = ?", (row["contact_id"],)).fetchone()
            cards.append({"row": row, "subject": subject, "body": body, "problem": problem, "contact": contact,
                          "fingerprint": file_fingerprint(row),
                          "warnings": read_json_list(row["warnings"]), "evidence": read_json_list(row["evidence"])})
        current = settings()
        return render(request, db, "review.html", cards=cards, waiting=db.approved_unsent(),
                      suggested=picker_value(next_send_slot(current.send_hours, now())), settings=current)

    @app.post("/emails/{email_id}/decide")
    def decide(email_id: int, action: str = Form(...), subject: str = Form(""), body: str = Form(""),
               checked: str = Form(""), schedule_at: str = Form(""), file_hash: str = Form(""),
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
        if action == "save":
            return redirect("/review", msg=f"Saved draft {email_id} (file and database).", anchor=anchor)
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
