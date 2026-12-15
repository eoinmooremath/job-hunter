"""Gmail integration, without OAuth: the same app password the SMTP sender uses, over IMAP.

- Links that open a sent email's thread, or everything with one person, in Gmail.
- Save approved emails to Gmail Drafts, for people who would rather press Send in Gmail themselves.
  An email saved there leaves the send queue ('in_drafts'), so a send run never also sends it.
  The same checks as sending apply: only approved emails, never to a do-not-contact or suppressed
  address, never a second email to an address that has already had one.
- Sync: read Gmail's Sent folder (read-only) to notice which of those drafts were sent, and record
  them as sent with Gmail's own Message-ID and time, so replies and follow-ups work as usual.

Nothing here sends an email.
"""

from __future__ import annotations

import email
import email.policy
import imaplib
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.utils import parseaddr, parsedate_to_datetime
from typing import Callable, ContextManager, Mapping
from urllib.parse import quote

from . import documents
from .db import Database
from .sending import MailServer, SendingSettings, _blocked_reason, build_message, local_now, to_utc_iso

GMAIL_HOSTS = ("smtp.gmail.com", "imap.gmail.com")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def is_gmail(server: MailServer, from_email: str = "") -> bool:
    domain = from_email.rsplit("@", 1)[-1].lower() if "@" in from_email else ""
    return server.host in GMAIL_HOSTS or server.imap_host in GMAIL_HOSTS or domain in ("gmail.com", "googlemail.com")


def _account(account: str) -> str:
    # Gmail accepts the address in place of the account index, which picks the right account
    # when several are signed in.
    return quote(account, safe="@.") if account else "0"


def thread_url(message_id: str, account: str = "") -> str:
    """Open the message with this Message-ID (and so its thread) in Gmail."""
    bare = message_id.strip().strip("<>")
    return f"https://mail.google.com/mail/u/{_account(account)}/#search/{quote('rfc822msgid:' + bare, safe='')}"


def person_url(address: str, account: str = "") -> str:
    """Everything to or from one address, in Gmail."""
    return f"https://mail.google.com/mail/u/{_account(account)}/#search/{quote(f'from:{address} OR to:{address}', safe='')}"


def imap_date(day: datetime) -> str:
    """IMAP's date format, independent of the machine's locale."""
    return f"{day.day:02d}-{MONTHS[day.month - 1]}-{day.year}"


LIST_LINE = re.compile(rb'^\((?P<flags>[^)]*)\) (?:"[^"]*"|NIL) (?P<name>.+)$')


def special_folder(imap: imaplib.IMAP4, flag: str, fallback: str) -> str:
    """The mailbox carrying a special-use flag (\\Drafts, \\Sent), quoted for IMAP commands.

    Gmail names these by the account's language ("[Gmail]/Drafts", "[Gmail]/Brouillons"), so the
    flag is the reliable way to find them.
    """
    status, lines = imap.list()
    if status == "OK":
        for line in lines or []:
            if not isinstance(line, bytes):
                continue
            match = LIST_LINE.match(line)
            if match and flag.lower().encode() in match.group("flags").lower().split():
                name = match.group("name").decode("utf-8", "replace").strip()
                return name if name.startswith('"') else f'"{name}"'
    return f'"{fallback}"'


# ---- saving to Drafts -------------------------------------------------------------------


@dataclass
class DraftsReport:
    saved: list[int] = field(default_factory=list)
    skipped: list[tuple[int, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def summary(self) -> str:
        text = f"{len(self.saved)} saved to Gmail Drafts"
        if self.skipped:
            text += f", {len(self.skipped)} skipped"
        return text + "."


def save_to_drafts(db: Database, settings: SendingSettings, connect: Callable[[], ContextManager[imaplib.IMAP4]],
                   email_ids: list[int]) -> DraftsReport:
    """Put approved emails in Gmail Drafts. Each one leaves the send queue once saved."""
    report = DraftsReport()
    if not settings.from_email:
        report.notes.append("sender.email is empty in config.yaml, so there is no From address.")
        return report
    rows = []
    for email_id in email_ids:
        row = db.conn.execute(
            "SELECT e.*, c.do_not_contact FROM emails e JOIN contacts c ON c.id = e.contact_id WHERE e.id = ?",
            (email_id,),
        ).fetchone()
        reason = "no such email" if row is None else _blocked_reason(db, row)
        if reason:
            report.skipped.append((email_id, reason))
        else:
            rows.append(row)
    if not rows:
        return report
    try:
        with connect() as imap:
            drafts = special_folder(imap, "\\Drafts", "[Gmail]/Drafts")
            for row in rows:
                message = build_message(row, settings)
                documents.attach(db, message, row["id"])
                status, _ = imap.append(drafts, "(\\Draft)", imaplib.Time2Internaldate(time.time()),
                                        message.as_bytes())
                if status != "OK":
                    report.skipped.append((row["id"], f"Gmail refused the draft ({status})"))
                    continue
                db.mark_in_drafts(row["id"], message["Message-ID"])
                report.saved.append(row["id"])
    except Exception as exc:  # noqa: BLE001 - could not reach or log in to Gmail; what was saved stays recorded
        report.notes.append(f"Could not use Gmail: {type(exc).__name__}: {exc}")
    return report


# ---- noticing what was sent from Gmail ----------------------------------------------------


@dataclass
class SyncReport:
    checked: int = 0
    marked_sent: list[int] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _norm_subject(subject: str) -> str:
    return " ".join((subject or "").split()).lower()


def match_sent(db: Database, messages: list[email.message.Message]) -> SyncReport:
    """Mark emails waiting in Gmail Drafts as sent when a Sent message matches them.

    A match is the same Message-ID, or else the same recipient and subject sent after the draft
    was saved.
    """
    report = SyncReport()
    waiting = db.emails_in_drafts()
    for message in messages:
        report.checked += 1
        message_id = (message.get("Message-ID") or "").strip()
        recipients = {addr.lower() for _, addr in email.utils.getaddresses(message.get_all("To", []))}
        subject = _norm_subject(message.get("Subject", ""))
        try:
            sent = parsedate_to_datetime(message.get("Date")) if message.get("Date") else None
        except (TypeError, ValueError):
            sent = None
        for row in waiting:
            if row["id"] in report.marked_sent:
                continue
            same_id = message_id and message_id == row["message_id"]
            same_mail = row["to_email"].lower() in recipients and subject == _norm_subject(row["subject"])
            if same_id or same_mail:
                at = to_utc_iso(sent) if sent else to_utc_iso(local_now())
                if db.mark_sent_from_gmail(row["id"], message_id or row["message_id"], at):
                    report.marked_sent.append(row["id"])
                break
    return report


def fetch_sent_headers(imap: imaplib.IMAP4, since: datetime) -> list[email.message.Message]:
    """Headers of Sent messages since `since`, read without changing anything."""
    imap.select(special_folder(imap, "\\Sent", "[Gmail]/Sent Mail"), readonly=True)
    status, data = imap.search(None, "SINCE", imap_date(since))
    if status != "OK" or not data or not data[0]:
        return []
    messages = []
    for number in data[0].split():
        status, parts = imap.fetch(number, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID TO SUBJECT DATE)])")
        if status != "OK":
            continue
        for part in parts:
            if isinstance(part, tuple) and len(part) > 1:
                messages.append(email.message_from_bytes(part[1], policy=email.policy.compat32))
    return messages


def sync_sent(db: Database, connect: Callable[[], ContextManager[imaplib.IMAP4]], days: int = 30,
              now: datetime | None = None) -> SyncReport:
    if not db.emails_in_drafts():
        report = SyncReport()
        report.notes.append("No emails are waiting in Gmail Drafts.")
        return report
    try:
        with connect() as imap:
            messages = fetch_sent_headers(imap, (now or local_now()) - timedelta(days=days))
    except Exception as exc:  # noqa: BLE001
        report = SyncReport()
        report.notes.append(f"Could not read Gmail's Sent folder: {type(exc).__name__}: {exc}")
        return report
    return match_sent(db, messages)


def links_for(row: Mapping, account: str) -> dict[str, str]:
    """Gmail links for one email row: its thread (once sent) and the person."""
    out = {"person": person_url(row["to_email"], account)}
    if row["message_id"] and row["status"] in ("sent", "in_drafts"):
        out["thread"] = thread_url(row["message_id"], account)
    return out
