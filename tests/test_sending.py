import email
import smtplib
from contextlib import contextmanager
from datetime import datetime, time, timezone

from job_hunter.db import Database
from job_hunter.sending import (
    MailServer, SendingSettings, check_replies, next_send_slot, record_replies, send_due, to_utc_iso,
)

MONDAY_10AM = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
ON = {"outreach": {"sending_enabled": True}, "sender": {"email": "alex@example.com", "name": "Alex Demo"}}


class StubMailer:
    """Stands in for SMTP: records messages, or raises for chosen recipients."""

    def __init__(self, fail: dict | None = None):
        self.sent, self.fail, self.opened = [], fail or {}, 0

    def send(self, message):
        if message["To"] in self.fail:
            raise self.fail[message["To"]]
        self.sent.append(message)

    @contextmanager
    def connect(self):
        self.opened += 1
        yield self


def settings(**outreach) -> SendingSettings:
    return SendingSettings.from_raw({**ON, "outreach": {**ON["outreach"], **outreach}})


# ---- settings ------------------------------------------------------------------------


def test_settings_default_to_off_and_cautious():
    s = SendingSettings.from_raw({})
    assert (s.sending_enabled, s.daily_send_limit, s.problems) == (False, 5, [])
    assert s.send_hours.days == [0, 1, 2, 3, 4] and (s.send_hours.start, s.send_hours.end) == (time(9), time(17))
    assert SendingSettings.from_raw(None).sending_enabled is False


def test_settings_are_read_tolerantly():
    s = SendingSettings.from_raw({"outreach": {"sending_enabled": "yes", "daily_send_limit": "lots",
                                               "send_hours": {"days": ["Funday"], "start": 18, "end": 9},
                                               "unknown_key": 1}, "sender": "not a mapping"})
    assert s.sending_enabled is False and s.daily_send_limit == 5  # bad values fall back to the safe default
    assert s.send_hours.days == [0, 1, 2, 3, 4] and s.send_hours.start == time(9)
    assert len(s.problems) == 4 and s.from_email == ""
    s = SendingSettings.from_raw({"outreach": {"daily_send_limit": 2,
                                               "send_hours": {"days": "mon-wed", "start": "08:30", "end": "12"}}})
    assert (s.daily_send_limit, s.send_hours.days, s.send_hours.start, s.send_hours.end) == \
        (2, [0, 1, 2], time(8, 30), time(12))
    assert SendingSettings.from_raw({"outreach": {"send_hours": {"days": "every day"}}}).send_hours.days == list(range(7))
    assert SendingSettings.from_raw({"outreach": {"send_hours": {"days": ["sat", 6]}}}).send_hours.days == [5, 6]


def test_mail_server_from_env():
    server = MailServer.from_env({"SMTP_HOST": "smtp.gmail.com", "SMTP_PORT": "465", "SMTP_USER": "a@example.com"})
    assert (server.port, server.imap_host, server.missing()) == (465, "imap.gmail.com", ["SMTP_PASSWORD"])
    assert MailServer.from_env({}).missing() == ["SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"]


def test_next_send_slot():
    s = settings()
    assert next_send_slot(s.send_hours, MONDAY_10AM) == datetime(2026, 12, 14, 10, 15, tzinfo=timezone.utc)
    saturday = datetime(2026, 12, 19, 11, 0, tzinfo=timezone.utc)
    assert next_send_slot(s.send_hours, saturday) == datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)


# ---- the rules ----------------------------------------------------------------------


def test_sending_off_is_a_dry_run(demo):
    db, stub = Database(demo["db_path"]), StubMailer()
    report = send_due(db, SendingSettings.from_raw({}), stub.connect, now=MONDAY_10AM)
    assert report.dry_run and stub.opened == 0 and report.sent == []
    assert [i.email_id for i in report.would_send] == [demo["due"]]  # not the one scheduled for January
    assert [i.email_id for i in report.blocked] == [demo["dnc"]]  # do-not-contact
    assert any("Sending is off" in n for n in report.notes)
    assert db.email(demo["due"])["status"] == "approved" and db.email(demo["due"])["sent_at"] is None


def test_sends_only_approved_due_emails_and_records_them(demo):
    db, stub = Database(demo["db_path"]), StubMailer()
    report = send_due(db, settings(), stub.connect, now=MONDAY_10AM)
    assert not report.dry_run
    assert [i.email_id for i in report.sent] == [demo["due"]]
    [message] = stub.sent
    assert message["To"] == "sam@example.com" and message["From"] == "Alex Demo <alex@example.com>"
    assert message["Subject"] == "Data role at Samplesoft" and message["Message-ID"].endswith("@example.com>")
    assert "I build data platforms." in message.get_content()
    row = db.email(demo["due"])
    assert row["status"] == "sent" and row["message_id"] == message["Message-ID"] and row["sent_at"]
    assert [e["kind"] for e in db.events(demo["due"])] == ["sent"]
    # Drafts, the blocked contact and the one scheduled for later stay as they were.
    assert db.email(demo["clean"])["status"] == "draft" and db.email(demo["warn"])["status"] == "draft"
    assert db.email(demo["dnc"])["status"] == "approved" and db.email(demo["later"])["status"] == "approved"
    # Nothing is sent twice.
    again = send_due(db, settings(), stub.connect, now=MONDAY_10AM)
    assert again.sent == [] and len(stub.sent) == 1


def test_a_draft_is_never_sent_even_with_a_past_schedule(demo):
    db, stub = Database(demo["db_path"]), StubMailer()
    db.schedule_email(demo["clean"], "2026-12-01T09:00:00+00:00")
    send_due(db, settings(), stub.connect, now=MONDAY_10AM)
    assert "pat@example.com" not in [m["To"] for m in stub.sent]


def test_outside_the_window_nothing_is_sent(demo):
    db, stub = Database(demo["db_path"]), StubMailer()
    for moment in (datetime(2026, 12, 19, 11, 0, tzinfo=timezone.utc),  # Saturday
                   datetime(2026, 12, 14, 8, 59, tzinfo=timezone.utc),  # Monday, too early
                   datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)):  # Monday, closed at 17:00
        report = send_due(db, settings(), stub.connect, now=moment)
        assert report.sent == [] and [i.email_id for i in report.held] == [demo["due"]]
    assert stub.sent == [] and stub.opened == 0
    weekend = settings(send_hours={"days": "every day", "start": 10, "end": 12})
    saturday = datetime(2026, 12, 19, 11, 0, tzinfo=timezone.utc)
    assert len(send_due(db, weekend, stub.connect, now=saturday).sent) == 1


def test_daily_cap(demo):
    db, stub = Database(demo["db_path"]), StubMailer()
    db.schedule_email(demo["later"], None)  # now two are due
    report = send_due(db, settings(daily_send_limit=1), stub.connect, now=MONDAY_10AM)
    assert len(report.sent) == 1 and len(report.held) == 1 and "over today's limit" in report.held[0].detail
    assert send_due(db, settings(daily_send_limit=1), stub.connect, now=MONDAY_10AM).sent == []
    # The next day there is room again.
    tuesday = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
    assert len(send_due(db, settings(daily_send_limit=1), stub.connect, now=tuesday).sent) == 1
    assert len(stub.sent) == 2
    assert send_due(db, settings(daily_send_limit=0), stub.connect, now=tuesday).sent == []


def test_suppressed_addresses_are_never_sent(demo):
    db, stub = Database(demo["db_path"]), StubMailer()
    db.set_outcome(demo["sent"], "bounced")
    db.schedule_email(demo["later"], None)
    # An approved email to an address that bounced before, and one to an address already emailed.
    db.conn.execute("UPDATE emails SET to_email = 'kim@example.com' WHERE id = ?", (demo["due"],))
    db.conn.commit()
    report = send_due(db, settings(), stub.connect, now=MONDAY_10AM)
    assert [m["To"] for m in stub.sent] == ["lee@example.com"]
    reasons = {i.email_id: i.detail for i in report.blocked}
    assert "suppressed" in reasons[demo["due"]] and "do-not-contact" in reasons[demo["dnc"]]
    db.set_outcome(demo["sent"], "")
    db.conn.execute("UPDATE emails SET status = 'approved', to_email = 'kim@example.com' WHERE id = ?", (demo["later"],))
    db.conn.execute("UPDATE emails SET sent_at = NULL, message_id = '' WHERE id = ?", (demo["later"],))
    db.conn.commit()
    report = send_due(db, settings(), stub.connect, now=MONDAY_10AM)
    assert "already been sent" in {i.email_id: i.detail for i in report.blocked}[demo["later"]]


def test_a_failure_is_recorded_once_and_not_retried(demo):
    db = Database(demo["db_path"])
    db.schedule_email(demo["later"], None)
    refused = smtplib.SMTPRecipientsRefused({"sam@example.com": (550, b"no such user")})
    stub = StubMailer(fail={"sam@example.com": refused})
    report = send_due(db, settings(), stub.connect, now=MONDAY_10AM)
    assert [i.email_id for i in report.failed] == [demo["due"]]
    assert [m["To"] for m in stub.sent] == ["lee@example.com"]  # a refused recipient does not stop the run
    row = db.email(demo["due"])
    assert row["status"] == "failed" and "SMTPRecipientsRefused" in row["send_error"] and row["sent_at"] is None
    assert [e["kind"] for e in db.events(demo["due"])] == ["send_failed"]
    # The next run leaves it alone until a person retries it.
    assert send_due(db, settings(), stub.connect, now=MONDAY_10AM).failed == []
    assert db.retry_failed(demo["due"]) and db.email(demo["due"])["status"] == "approved"


def test_a_server_failure_stops_the_run(demo):
    db = Database(demo["db_path"])
    db.schedule_email(demo["later"], None)  # no time set: it goes first
    stub = StubMailer(fail={"lee@example.com": smtplib.SMTPServerDisconnected("gone")})
    report = send_due(db, settings(), stub.connect, now=MONDAY_10AM)
    assert [i.email_id for i in report.failed] == [demo["later"]] and stub.sent == []
    assert db.email(demo["due"])["status"] == "approved"  # not attempted, not marked
    assert any("Stopped" in n for n in report.notes)


def test_a_login_failure_marks_nothing(demo):
    db = Database(demo["db_path"])

    @contextmanager
    def broken():
        raise smtplib.SMTPAuthenticationError(535, b"bad credentials")
        yield  # pragma: no cover

    report = send_due(db, settings(), broken, now=MONDAY_10AM)
    assert report.sent == report.failed == [] and "Could not use the mail server" in report.notes[-1]
    assert db.email(demo["due"])["status"] == "approved"


def test_dry_run_flag_and_missing_sender(demo):
    db, stub = Database(demo["db_path"]), StubMailer()
    assert send_due(db, settings(), stub.connect, now=MONDAY_10AM, dry_run=True).would_send
    no_from = SendingSettings.from_raw({"outreach": {"sending_enabled": True}})
    report = send_due(db, no_from, stub.connect, now=MONDAY_10AM)
    assert report.dry_run and "sender.email" in " ".join(report.notes)
    assert send_due(db, settings(), None, now=MONDAY_10AM).dry_run  # no mail server: nothing sent
    assert stub.sent == []


# ---- replies ------------------------------------------------------------------------------


def message(**headers) -> email.message.Message:
    msg = email.message.Message()
    for key, value in headers.items():
        msg[key.replace("_", "-")] = value
    return msg


def test_replies_are_matched_by_thread_or_address_and_recorded_once(demo):
    db = Database(demo["db_path"])
    report = record_replies(db, [
        message(From="Kim Sent <kim@example.com>", Subject="Re: Data role", Message_ID="<r1@example.com>",
                In_Reply_To="<demo-1@example.com>", Date="Tue, 08 Dec 2026 10:00:00 +0000"),
        message(From="someone@else.example.com", Subject="Newsletter", Message_ID="<n1@example.com>"),
    ])
    assert (report.checked, report.recorded) == (2, 1)
    [reply] = [e for e in db.events(demo["sent"]) if e["kind"] == "reply"]
    assert "matched by thread" in reply["note"] and reply["at"] == "2026-12-08T10:00:00+00:00"
    assert db.email(demo["sent"])["outcome"] == "replied"
    # The same message again, and a reply from a different address quoting the thread in References.
    report = record_replies(db, [
        message(From="kim@example.com", Message_ID="<r1@example.com>", In_Reply_To="<demo-1@example.com>"),
        message(From="assistant@example.com", Message_ID="<r2@example.com>",
                References="<other@x> <demo-1@example.com>"),
        message(From="KIM@example.com", Message_ID="<r3@example.com>", Subject="Following up"),
    ])
    assert report.recorded == 2
    notes = [e["note"] for e in db.events(demo["sent"]) if e["kind"] == "reply"]
    assert any("matched by thread" in n and "assistant@" in n for n in notes)
    assert any("matched by address" in n for n in notes)


def test_bounces_mark_the_outcome(demo):
    db = Database(demo["db_path"])
    record_replies(db, [message(From="mailer-daemon@googlemail.com", Message_ID="<b1@example.com>",
                                References="<demo-1@example.com>", Subject="Delivery Status Notification")])
    assert db.email(demo["sent"])["outcome"] == "bounced"
    assert db.is_suppressed_for_sending("kim@example.com")


class FakeImap:
    def __init__(self, raw_messages):
        self.raw = raw_messages
        self.selected = None

    def select(self, box, readonly=False):
        self.selected = (box, readonly)
        return "OK", [b"1"]

    def search(self, charset, *criteria):
        self.criteria = criteria
        return "OK", [" ".join(str(i + 1) for i in range(len(self.raw))).encode()]

    def fetch(self, number, parts):
        return "OK", [(b"header", self.raw[int(number) - 1]), b")"]


def test_check_replies_reads_the_inbox_read_only(demo):
    db = Database(demo["db_path"])
    imap = FakeImap([
        b"From: kim@example.com\r\nSubject: Re: Data role\r\nMessage-ID: <r9@example.com>\r\n"
        b"In-Reply-To: <demo-1@example.com>\r\n\r\n",
        b"From: alex@example.com\r\nMessage-ID: <demo-1@example.com>\r\n\r\n",  # our own sent copy
    ])

    @contextmanager
    def connect():
        yield imap

    report = check_replies(db, connect, days=14, now=MONDAY_10AM)
    assert (report.checked, report.recorded) == (1, 1)
    assert imap.selected == ("INBOX", True) and imap.criteria == ("SINCE", "30-Nov-2026")


def test_cli_send_is_dry_unless_turned_on(demo, tmp_path, capsys, monkeypatch):
    from job_hunter import cli

    for key in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"):
        monkeypatch.delenv(key, raising=False)
    config = tmp_path / "config.yaml"
    config.write_text(f"database: {demo['db_path']!r}\noutreach:\n  daily_send_limit: 3\n", encoding="utf-8")
    assert cli.main(["--config", str(config), "send"]) == 0
    out = capsys.readouterr().out
    assert "Dry run" in out and "Sending is off" in out
    assert Database(demo["db_path"]).email(demo["due"])["status"] == "approved"
    # Turned on but with no mail server in the environment: it refuses rather than guessing.
    config.write_text(f"database: {demo['db_path']!r}\noutreach:\n  sending_enabled: true\n", encoding="utf-8")
    assert cli.main(["--config", str(config), "send"]) == 1
    assert "SMTP_HOST" in capsys.readouterr().out


def test_utc_storage_of_local_times():
    assert to_utc_iso(datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)) == "2026-12-14T09:00:00+00:00"


# ---- the claim before sending ----------------------------------------------------------


def test_an_email_caught_mid_send_is_never_sent_again(demo):
    db, stub = Database(demo["db_path"]), StubMailer()
    assert db.claim_for_sending(demo["due"]) and not db.claim_for_sending(demo["due"])  # one run wins
    report = send_due(db, settings(), stub.connect, now=MONDAY_10AM)
    assert stub.sent == [] and demo["due"] not in [i.email_id for i in report.sent]
    assert db.email(demo["due"])["status"] == "sending"
    # It counts toward today's limit, and nobody else at that address can be sent to meanwhile.
    assert db.sent_count_since(to_utc_iso(MONDAY_10AM.replace(hour=0))) == 1
    assert db.address_already_sent("SAM@example.com", other_than=0)


def test_an_interrupted_send_is_settled_by_hand(demo):
    db = Database(demo["db_path"])
    db.claim_for_sending(demo["due"])
    assert db.resolve_sending(demo["due"], was_sent=True)
    row = db.email(demo["due"])
    assert row["status"] == "sent" and row["sent_at"]
    assert not db.resolve_sending(demo["due"], was_sent=False)  # only a 'sending' email
    db.decide_email(demo["later"], "approved")
    db.claim_for_sending(demo["later"])
    assert db.resolve_sending(demo["later"], was_sent=False)
    assert db.email(demo["later"])["status"] == "failed" and db.retry_failed(demo["later"])


def test_each_sent_email_was_claimed_first(demo, monkeypatch):
    db, stub, claimed = Database(demo["db_path"]), StubMailer(), []
    original = db.claim_for_sending

    def spy(email_id):
        claimed.append((email_id, len(stub.sent)))  # what had been handed over when the claim was made
        return original(email_id)

    monkeypatch.setattr(db, "claim_for_sending", spy)
    report = send_due(db, settings(), stub.connect, now=MONDAY_10AM)
    assert [i.email_id for i in report.sent] == [demo["due"]] and claimed == [(demo["due"], 0)]
