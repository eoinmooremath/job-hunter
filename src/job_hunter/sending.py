"""Phase 3, step 2: send approved emails whose time has come, and notice replies.

Rules this module enforces, whoever calls it (the CLI or the dashboard):

- Nothing goes out unless `outreach.sending_enabled: true`; otherwise a run is dry and only
  reports what it would send.
- At most `outreach.daily_send_limit` emails per local day, and only inside
  `outreach.send_hours` (local time).
- Only approved, unsent emails are sent, never to a do-not-contact or suppressed address, and
  never to an address that has already been sent an email.
- A send is attempted once. The email is claimed ('sending') before it is handed to the server,
  so two runs cannot both send it, and one caught mid-send (the program died) is never sent
  again by itself. A failure parks the email as `failed` with the error; it is tried again only
  when a person puts it back in the queue.

There is no open tracking: a tracking pixel makes a cold email look like bulk mail and hurts
delivery. Replies are found by reading the inbox (check_replies).

The `outreach.*` keys used here are read straight from the raw config.yaml, tolerantly, so this
module does not depend on the shape of config.py.
"""

from __future__ import annotations

import email
import email.policy
import imaplib
import re
import smtplib
import ssl
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr
from pathlib import Path
from typing import Any, Callable, ContextManager, Iterable, Iterator, Mapping, Protocol

import yaml
from pydantic import BaseModel, Field

from .db import Database, now as utc_now

DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


# ---- settings -------------------------------------------------------------------------


def load_raw_config(path: str | Path) -> dict:
    """config.yaml as a plain dict; empty if the file is missing or unreadable."""
    path = Path(path)
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def _parse_clock(value: Any, default: time) -> time:
    """9, "9", "09:30" or "9:30" -> a time of day. 24 means the end of the day."""
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        hour = int(value)
        return time(23, 59, 59) if hour == 24 else time(hour, 0) if 0 <= hour < 24 else default
    if isinstance(value, str):
        match = re.fullmatch(r"\s*(\d{1,2})(?::(\d{2}))?\s*", value)
        if match:
            hour, minute = int(match.group(1)), int(match.group(2) or 0)
            if hour == 24 and minute == 0:
                return time(23, 59, 59)
            if 0 <= hour < 24 and 0 <= minute < 60:
                return time(hour, minute)
    return default


def _parse_days(value: Any) -> list[int] | None:
    """["mon", "tue"], [0, 1], "weekdays", "every day" or "mon-fri" -> weekday numbers (Monday is 0)."""
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("weekdays", "weekday"):
            return [0, 1, 2, 3, 4]
        if text in ("every day", "everyday", "daily", "all", "any"):
            return list(range(7))
        span = re.fullmatch(r"([a-z]{3})[a-z]*\s*-\s*([a-z]{3})[a-z]*", text)
        if span and span.group(1) in DAY_NAMES and span.group(2) in DAY_NAMES:
            start, end = DAY_NAMES.index(span.group(1)), DAY_NAMES.index(span.group(2))
            return list(range(start, end + 1)) if start <= end else None
        value = [part for part in re.split(r"[,\s]+", text) if part]
    if isinstance(value, list):
        days = set()
        for item in value:
            if isinstance(item, int) and not isinstance(item, bool) and 0 <= item <= 6:
                days.add(item)
            elif isinstance(item, str) and item.strip().lower()[:3] in DAY_NAMES:
                days.add(DAY_NAMES.index(item.strip().lower()[:3]))
            else:
                return None
        return sorted(days) if days else None
    return None


class SendHours(BaseModel):
    days: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4])  # Monday is 0
    start: time = time(9, 0)
    end: time = time(17, 0)

    def allows(self, local: datetime) -> bool:
        return local.weekday() in self.days and self.start <= local.time() < self.end

    def describe(self) -> str:
        days = ("weekdays" if self.days == [0, 1, 2, 3, 4] else "every day" if self.days == list(range(7))
                else ", ".join(DAY_NAMES[d].title() for d in self.days))
        return f"{days}, {self.start:%H:%M} to {self.end:%H:%M} local time"


class SendingSettings(BaseModel):
    """The `outreach.*` sending keys and the From address, read tolerantly from the raw config.

    A missing or malformed value falls back to its default and is listed in `problems`; the
    defaults are the cautious choice (sending off, 5 a day, weekday office hours).
    """

    sending_enabled: bool = False
    daily_send_limit: int = 5
    send_hours: SendHours = Field(default_factory=SendHours)
    from_email: str = ""
    from_name: str = ""
    problems: list[str] = Field(default_factory=list)

    @classmethod
    def from_raw(cls, raw: Mapping | None) -> "SendingSettings":
        raw = raw if isinstance(raw, Mapping) else {}
        outreach = raw.get("outreach") if isinstance(raw.get("outreach"), Mapping) else {}
        sender = raw.get("sender") if isinstance(raw.get("sender"), Mapping) else {}
        out = cls()

        enabled = outreach.get("sending_enabled", False)
        if enabled is True:
            out.sending_enabled = True
        elif enabled not in (False, None):
            out.problems.append(f"outreach.sending_enabled is {enabled!r}, not true or false; sending stays off")

        limit = outreach.get("daily_send_limit", 5)
        if isinstance(limit, int) and not isinstance(limit, bool) and limit >= 0:
            out.daily_send_limit = limit
        elif limit is not None:
            out.problems.append(f"outreach.daily_send_limit is {limit!r}; using 5")

        hours = outreach.get("send_hours")
        if isinstance(hours, Mapping):
            defaults = SendHours()
            days = _parse_days(hours.get("days", defaults.days))
            if days is None:
                out.problems.append(f"outreach.send_hours.days is {hours.get('days')!r}; using weekdays")
                days = defaults.days
            start = _parse_clock(hours.get("start", 9), defaults.start)
            end = _parse_clock(hours.get("end", 17), defaults.end)
            if start >= end:
                out.problems.append("outreach.send_hours.start is not before end; using 9 to 17")
                start, end = defaults.start, defaults.end
            out.send_hours = SendHours(days=days, start=start, end=end)
        elif hours is not None:
            out.problems.append(f"outreach.send_hours is {hours!r}, not a mapping; using weekdays 9 to 17")

        out.from_email = str(sender.get("email") or "").strip()
        out.from_name = str(sender.get("name") or "").strip()
        return out


@dataclass
class MailServer:
    """SMTP and IMAP details from the environment (.env). The password is a Gmail app password."""

    host: str = ""
    port: int = 587
    user: str = ""
    password: str = ""
    imap_host: str = ""
    imap_port: int = 993

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "MailServer":
        def number(key: str, default: int) -> int:
            try:
                return int(env.get(key) or default)
            except ValueError:
                return default
        host = (env.get("SMTP_HOST") or "").strip()
        imap = (env.get("IMAP_HOST") or "").strip() or ("imap.gmail.com" if host == "smtp.gmail.com" else "")
        return cls(host=host, port=number("SMTP_PORT", 587), user=(env.get("SMTP_USER") or "").strip(),
                   password=env.get("SMTP_PASSWORD") or "", imap_host=imap, imap_port=number("IMAP_PORT", 993))

    def missing(self) -> list[str]:
        return [key for key, value in (("SMTP_HOST", self.host), ("SMTP_USER", self.user),
                                       ("SMTP_PASSWORD", self.password)) if not value]


# ---- the mail connection ----------------------------------------------------------------


class Mailer(Protocol):
    def send(self, message: EmailMessage) -> None: ...


# Errors that belong to one message (a refused recipient); anything else stops the run.
PER_MESSAGE_ERRORS = (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError)


class SmtpMailer:
    def __init__(self, smtp: smtplib.SMTP):
        self.smtp = smtp

    def send(self, message: EmailMessage) -> None:
        self.smtp.send_message(message)


@contextmanager
def smtp_mailer(server: MailServer, timeout: float = 30) -> Iterator[SmtpMailer]:
    """One logged-in SMTP connection: implicit TLS on port 465, STARTTLS otherwise."""
    context = ssl.create_default_context()
    if server.port == 465:
        smtp: smtplib.SMTP = smtplib.SMTP_SSL(server.host, server.port, timeout=timeout, context=context)
    else:
        smtp = smtplib.SMTP(server.host, server.port, timeout=timeout)
        smtp.starttls(context=context)
    try:
        smtp.login(server.user, server.password)
        yield SmtpMailer(smtp)
    finally:
        try:
            smtp.quit()
        except smtplib.SMTPException:
            pass


MailerFactory = Callable[[], ContextManager[Mailer]]


# ---- sending ------------------------------------------------------------------------------


def to_utc_iso(moment: datetime) -> str:
    """An aware datetime (or a naive one taken as local time) as the UTC text the database stores."""
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def local_now() -> datetime:
    return datetime.now().astimezone()


def next_send_slot(hours: SendHours, now: datetime) -> datetime:
    """The next moment inside the sending window: soon, if the window is open, else when it opens."""
    if hours.allows(now):
        soon = (now + timedelta(minutes=15)).replace(second=0, microsecond=0)
        soon = soon.replace(minute=soon.minute - soon.minute % 15)
        if hours.allows(soon):
            return soon
    for offset in range(0, 8):
        day = (now + timedelta(days=offset)).replace(hour=hours.start.hour, minute=hours.start.minute,
                                                     second=0, microsecond=0)
        if day > now and hours.allows(day):
            return day
    return now


def build_message(row: Mapping, settings: SendingSettings) -> EmailMessage:
    message = EmailMessage()
    domain = settings.from_email.rsplit("@", 1)[-1] if "@" in settings.from_email else None
    message["Message-ID"] = make_msgid(domain=domain)
    message["From"] = formataddr((settings.from_name, settings.from_email)) if settings.from_name else settings.from_email
    message["To"] = row["to_email"]
    message["Subject"] = row["subject"]
    message["Date"] = email.utils.formatdate(localtime=True)
    message.set_content(row["body"])
    return message


@dataclass
class Outcome:
    email_id: int
    to: str
    label: str  # "name at company"
    detail: str = ""


@dataclass
class SendReport:
    dry_run: bool
    sent: list[Outcome] = field(default_factory=list)
    would_send: list[Outcome] = field(default_factory=list)  # dry run: what a real run would send now
    held: list[Outcome] = field(default_factory=list)  # due, but outside the window or over the cap
    blocked: list[Outcome] = field(default_factory=list)  # never to be sent as things stand
    failed: list[Outcome] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def summary(self) -> str:
        if self.dry_run:
            head = f"Dry run: {len(self.would_send)} would be sent now"
        else:
            head = f"{len(self.sent)} sent"
        parts = [head]
        if self.failed:
            parts.append(f"{len(self.failed)} failed")
        if self.held:
            parts.append(f"{len(self.held)} held")
        if self.blocked:
            parts.append(f"{len(self.blocked)} blocked")
        return ", ".join(parts) + "."


def _blocked_reason(db: Database, row: Mapping) -> str:
    if row["status"] != "approved":
        return f"status is {row['status']}, not approved"
    if row["sent_at"] or row["message_id"]:
        return "already sent"
    if not row["to_email"] or "@" not in row["to_email"]:
        return "no usable address"
    if row["do_not_contact"]:
        return "the contact is marked do-not-contact"
    if db.is_suppressed_for_sending(row["to_email"]):
        return "the address is suppressed (do-not-contact, an earlier bounce, or declined)"
    if db.address_already_sent(row["to_email"], other_than=row["id"]):
        return "this address has already been sent an email"
    from . import documents  # attachments approved with the email must be there to send it

    return documents.unprepared(db, row["id"])


def send_due(db: Database, settings: SendingSettings, mailer_factory: MailerFactory | None = None,
             now: datetime | None = None, dry_run: bool = False,
             log: Callable[[str], None] = lambda _: None) -> SendReport:
    """Send the approved emails whose scheduled time has passed, within the rules above.

    `now` is the current local time (aware); it decides the window, the day for the cap, and
    which scheduled times have passed. A real send needs `mailer_factory`.
    """
    injected = now is not None  # a test clock: stamp sends with it too
    now = (now or local_now())
    if now.tzinfo is None:
        now = now.astimezone()
    dry = dry_run or not settings.sending_enabled
    report = SendReport(dry_run=dry)
    report.notes.extend(settings.problems)
    if not settings.sending_enabled:
        report.notes.append("Sending is off (outreach.sending_enabled is not true), so nothing was sent.")
    elif not dry and mailer_factory is None:
        report.notes.append("No mail server is set up, so nothing was sent.")
        report.dry_run = dry = True
    if not dry and not settings.from_email:
        report.notes.append("sender.email is empty in config.yaml, so nothing was sent.")
        report.dry_run = dry = True

    candidates: list[tuple[Mapping, Outcome]] = []
    for row in db.due_emails(to_utc_iso(now)):
        item = Outcome(row["id"], row["to_email"], f"{row['contact_name']} at {row['company']}")
        reason = _blocked_reason(db, row)
        if reason:
            item.detail = reason
            report.blocked.append(item)
        else:
            candidates.append((row, item))

    if candidates and not settings.send_hours.allows(now):
        report.notes.append(f"Outside the sending window ({settings.send_hours.describe()}).")
        for _, item in candidates:
            item.detail = "outside the sending window"
            report.held.append(item)
        return report

    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    room = max(0, settings.daily_send_limit - db.sent_count_since(to_utc_iso(day_start)))
    if len(candidates) > room:
        report.notes.append(f"Daily limit of {settings.daily_send_limit} reached after {room} more today.")
        for _, item in candidates[room:]:
            item.detail = "over today's limit"
            report.held.append(item)
        candidates = candidates[:room]

    if dry:
        for _, item in candidates:
            report.would_send.append(item)
        return report
    if not candidates:
        return report

    try:
        with mailer_factory() as mailer:  # type: ignore[misc]
            for row, item in candidates:
                # Read the row again just before sending: it may have changed since the list was made.
                fresh = db.conn.execute(
                    "SELECT e.*, c.do_not_contact FROM emails e JOIN contacts c ON c.id = e.contact_id "
                    "WHERE e.id = ?", (row["id"],)
                ).fetchone()
                reason = _blocked_reason(db, fresh) if fresh else "deleted"
                if reason:
                    item.detail = reason
                    report.blocked.append(item)
                    continue
                if not db.claim_for_sending(row["id"]):
                    item.detail = "another send run took it"
                    report.blocked.append(item)
                    continue
                message = build_message(fresh, settings)
                from . import documents

                documents.attach(db, message, row["id"])
                try:
                    mailer.send(message)
                except Exception as exc:  # noqa: BLE001 - every failure is recorded, none retried
                    item.detail = f"{type(exc).__name__}: {exc}"
                    db.mark_send_failed(row["id"], item.detail)
                    report.failed.append(item)
                    log(f"  failed {row['id']}: {item.label}: {item.detail}")
                    if not isinstance(exc, PER_MESSAGE_ERRORS):
                        report.notes.append("Stopped after a failure that is not specific to one message.")
                        break
                    continue
                db.mark_sent(row["id"], message["Message-ID"], to_utc_iso(now) if injected else utc_now())
                report.sent.append(item)
                log(f"  sent {row['id']}: {item.label} <{item.to}>")
    except Exception as exc:  # noqa: BLE001 - could not connect or log in; nothing was marked
        report.notes.append(f"Could not use the mail server: {type(exc).__name__}: {exc}")
    return report


# ---- replies ------------------------------------------------------------------------------


@dataclass
class ReplyReport:
    checked: int = 0
    recorded: int = 0
    notes: list[str] = field(default_factory=list)


BOUNCE_SENDERS = re.compile(r"^(mailer-daemon|postmaster)@", re.I)


def _ids(header: str | None) -> list[str]:
    return re.findall(r"<[^<>\s]+>", header or "")


def match_reply(db: Database, message: email.message.Message) -> tuple[int, str] | None:
    """Which sent email this message answers, and how: by In-Reply-To/References, else by sender."""
    for message_id in _ids(message.get("In-Reply-To")) + _ids(message.get("References")):
        row = db.sent_email_by_message_id(message_id)
        if row is not None:
            return row["id"], "thread"
    sender = parseaddr(message.get("From") or "")[1]
    if sender:
        rows = db.sent_emails_to(sender)
        if rows:
            return rows[0]["id"], "address"
    return None


def record_replies(db: Database, messages: Iterable[email.message.Message]) -> ReplyReport:
    report = ReplyReport()
    for message in messages:
        report.checked += 1
        found = match_reply(db, message)
        if found is None:
            continue
        email_id, how = found
        sender = parseaddr(message.get("From") or "")[1]
        bounce = bool(BOUNCE_SENDERS.match(sender))
        ref = (message.get("Message-ID") or "").strip() or f"{sender}|{message.get('Date')}|{message.get('Subject')}"
        kind = "bounce" if bounce else "reply"
        note = f"from {sender}: {message.get('Subject') or '(no subject)'} (matched by {how})"
        when = message.get("Date")
        try:
            at = to_utc_iso(email.utils.parsedate_to_datetime(when)) if when else None
        except (TypeError, ValueError):
            at = None
        if db.add_event(email_id, kind, note, ref=ref, at=at):
            report.recorded += 1
            row = db.email(email_id)
            if row is not None and not row["outcome"]:
                db.set_outcome(email_id, "bounced" if bounce else "replied", "found in the inbox")
    return report


def fetch_inbox_headers(imap: imaplib.IMAP4, since: datetime) -> list[email.message.Message]:
    """Headers of inbox messages received since `since`, read without marking them as read."""
    imap.select("INBOX", readonly=True)
    status, data = imap.search(None, "SINCE", since.strftime("%d-%b-%Y"))
    if status != "OK" or not data or not data[0]:
        return []
    messages = []
    fields = "BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES)]"
    for number in data[0].split():
        status, parts = imap.fetch(number, f"({fields})")
        if status != "OK":
            continue
        for part in parts:
            if isinstance(part, tuple) and len(part) > 1:
                messages.append(email.message_from_bytes(part[1], policy=email.policy.compat32))
    return messages


@contextmanager
def imap_login(server: MailServer, timeout: float = 30) -> Iterator[imaplib.IMAP4]:
    imap = imaplib.IMAP4_SSL(server.imap_host, server.imap_port, timeout=timeout)
    try:
        imap.login(server.user, server.password)
        yield imap
    finally:
        try:
            imap.logout()
        except (imaplib.IMAP4.error, OSError):
            pass


def check_replies(db: Database, connect: Callable[[], ContextManager[imaplib.IMAP4]], days: int = 30,
                  now: datetime | None = None) -> ReplyReport:
    since = (now or local_now()) - timedelta(days=days)
    try:
        with connect() as imap:
            messages = fetch_inbox_headers(imap, since)
    except Exception as exc:  # noqa: BLE001
        report = ReplyReport()
        report.notes.append(f"Could not read the inbox: {type(exc).__name__}: {exc}")
        return report
    # Our own sent copies can turn up too; they are not replies.
    own = {row["message_id"] for row in db.conn.execute("SELECT message_id FROM emails WHERE message_id != ''")}
    return record_replies(db, (m for m in messages if (m.get("Message-ID") or "").strip() not in own))


__all__ = [
    "SendingSettings", "SendHours", "MailServer", "SendReport", "send_due", "smtp_mailer", "load_raw_config",
    "check_replies", "record_replies", "match_reply", "imap_login", "to_utc_iso",
]
