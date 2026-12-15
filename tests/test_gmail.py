"""Gmail drafts, Sent sync, follow-ups, CSV export and the overview charts, with IMAP faked."""

from contextlib import contextmanager
from datetime import date, datetime, timezone

from fastapi.testclient import TestClient

from job_hunter import gmail
from job_hunter.db import Database
from job_hunter.sending import SendingSettings, send_due
from job_hunter.web import create_app
from job_hunter.web import charts
from job_hunter.web.app import csv_safe

MONDAY_10AM = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
RAW = {"outreach": {"sending_enabled": True, "follow_up_days": 3},
       "sender": {"email": "alex@gmail.com", "name": "Alex Demo"}}


def sent_message(to: str, subject: str, message_id: str, date_header: str = "Mon, 14 Dec 2026 11:00:00 +0000") -> bytes:
    return (f"Message-ID: {message_id}\r\nTo: {to}\r\nSubject: {subject}\r\nDate: {date_header}\r\n\r\n").encode()


class FakeImap:
    """Just enough of imaplib.IMAP4 for Gmail: special-use folders, append, read-only search and fetch."""

    def __init__(self, sent=(), inbox=(), refuse_append=False):
        self.appended, self.selected, self.readonly = [], None, []
        self.boxes = {'"[Gmail]/Sent Mail"': list(sent), "INBOX": list(inbox)}
        self.refuse_append = refuse_append

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"',
                      b'(\\HasNoChildren \\Drafts) "/" "[Gmail]/Brouillons"',
                      b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Sent Mail"']

    def append(self, mailbox, flags, when, data):
        if self.refuse_append:
            return "NO", [b"quota"]
        self.appended.append((mailbox, flags, data))
        return "OK", [b"APPEND completed"]

    def select(self, mailbox, readonly=False):
        self.selected = mailbox
        self.readonly.append(readonly)
        return "OK", [b"1"]

    def search(self, charset, *criteria):
        count = len(self.boxes.get(self.selected, []))
        return "OK", [b" ".join(str(i + 1).encode() for i in range(count))]

    def fetch(self, number, spec):
        return "OK", [(b"1 (BODY[HEADER] {99}", self.boxes[self.selected][int(number) - 1]), b")"]

    @contextmanager
    def connect(self):
        yield self


def app_client(demo, imap=None, raw=None) -> TestClient:
    return TestClient(create_app(demo["db_path"], raw_config=raw or RAW, env={}, clock=lambda: MONDAY_10AM,
                                 imap_factory=(imap or FakeImap()).connect, gmail_links=True))


def settings() -> SendingSettings:
    return SendingSettings.from_raw(RAW)


# ---- links and folders ----------------------------------------------------------------


def test_gmail_links():
    url = gmail.thread_url("<demo-1@example.com>", "alex@gmail.com")
    assert url == "https://mail.google.com/mail/u/alex@gmail.com/#search/rfc822msgid%3Ademo-1%40example.com"
    assert gmail.person_url("kim@example.com").endswith("#search/from%3Akim%40example.com%20OR%20to%3Akim%40example.com")
    assert gmail.thread_url("x@y").startswith("https://mail.google.com/mail/u/0/")


def test_special_folders_are_found_by_flag_not_name():
    imap = FakeImap()
    assert gmail.special_folder(imap, "\\Drafts", "[Gmail]/Drafts") == '"[Gmail]/Brouillons"'
    assert gmail.special_folder(imap, "\\Sent", "x") == '"[Gmail]/Sent Mail"'
    assert gmail.special_folder(imap, "\\Junk", "[Gmail]/Spam") == '"[Gmail]/Spam"'


def test_is_gmail():
    from job_hunter.sending import MailServer
    assert gmail.is_gmail(MailServer(host="smtp.gmail.com"))
    assert gmail.is_gmail(MailServer(), "someone@googlemail.com")
    assert not gmail.is_gmail(MailServer(host="smtp.example.com"), "a@example.com")


# ---- saving to Drafts ---------------------------------------------------------------------


def test_save_to_drafts_applies_the_sending_checks(demo):
    db, imap = Database(demo["db_path"]), FakeImap()
    report = gmail.save_to_drafts(db, settings(), imap.connect,
                                  [demo["due"], demo["later"], demo["dnc"], demo["clean"], 999])
    assert report.saved == [demo["due"], demo["later"]]
    reasons = dict(report.skipped)
    assert "do-not-contact" in reasons[demo["dnc"]] and "not approved" in reasons[demo["clean"]]
    assert reasons[999] == "no such email"
    [(box, flags, data), _] = imap.appended
    assert box == '"[Gmail]/Brouillons"' and flags == "(\\Draft)"
    assert b"From: Alex Demo <alex@gmail.com>" in data and b"To: sam@example.com" in data
    row = db.email(demo["due"])
    assert row["status"] == "in_drafts" and row["message_id"] and row["sent_at"] is None
    assert [e["kind"] for e in db.events(demo["due"])][-1] == "gmail_draft"
    # Out of the send queue: a send run cannot also send it, nor send anything else to that address.
    assert db.due_emails("2099-01-01T00:00:00+00:00") == [] or all(r["id"] != demo["due"] for r in db.due_emails("2099"))
    assert db.address_already_sent("sam@example.com", other_than=0)


def test_save_to_drafts_without_a_from_address_or_when_gmail_refuses(demo):
    db = Database(demo["db_path"])
    report = gmail.save_to_drafts(db, SendingSettings.from_raw({}), FakeImap().connect, [demo["due"]])
    assert report.saved == [] and "sender.email" in report.notes[0]
    report = gmail.save_to_drafts(db, settings(), FakeImap(refuse_append=True).connect, [demo["due"]])
    assert report.saved == [] and "refused" in report.skipped[0][1]
    assert db.email(demo["due"])["status"] == "approved"


def test_sync_marks_drafts_sent_from_gmail(demo):
    db = Database(demo["db_path"])
    gmail.save_to_drafts(db, settings(), FakeImap().connect, [demo["due"], demo["later"]])
    subject = db.email(demo["due"])["subject"]
    imap = FakeImap(sent=[
        sent_message("Sam Due <sam@example.com>", f"  {subject.upper()} ", "<gmail-123@mail.gmail.com>"),
        sent_message("lee@example.com", "A different subject", "<gmail-456@mail.gmail.com>"),
    ])
    report = gmail.sync_sent(db, imap.connect, now=MONDAY_10AM)
    assert report.marked_sent == [demo["due"]] and imap.readonly == [True]
    row = db.email(demo["due"])
    assert (row["status"], row["message_id"], row["sent_at"]) == \
        ("sent", "<gmail-123@mail.gmail.com>", "2026-12-14T11:00:00+00:00")
    assert db.email(demo["later"])["status"] == "in_drafts"
    # The same Message-ID also matches, even with an edited subject.
    later_id = db.email(demo["later"])["message_id"]
    report = gmail.match_sent(db, [__import__("email").message_from_bytes(
        sent_message("someone@else.example", "edited", later_id))])
    assert report.marked_sent == [demo["later"]]
    assert gmail.sync_sent(db, FakeImap().connect).notes == ["No emails are waiting in Gmail Drafts."]


# ---- the dashboard ------------------------------------------------------------------------


def test_gmail_buttons_on_the_dashboard(demo):
    imap = FakeImap()
    c = app_client(demo, imap)
    page = c.get(f"/emails/{demo['sent']}").text
    assert "rfc822msgid%3Ademo-1%40example.com" in page and "Open thread in Gmail" in page
    assert "Save to Gmail Drafts" in c.get(f"/emails/{demo['due']}").text
    response = c.post(f"/emails/{demo['due']}/gmail-draft", data={"back": "email"}, follow_redirects=False)
    assert "Saved+to+Gmail+Drafts" in response.headers["location"]
    page = c.get(f"/emails/{demo['due']}").text
    assert "Open Gmail Drafts" in page and "Back to send queue" in page
    assert "Waiting in Gmail Drafts" in c.get("/send").text
    c.post(f"/emails/{demo['due']}/drafts-back")
    assert Database(demo["db_path"]).email(demo["due"])["status"] == "approved"
    response = c.post("/gmail/drafts", follow_redirects=False)
    assert "saved+to+Gmail+Drafts" in response.headers["location"] and "do-not-contact" in response.headers["location"]


def test_sync_button_records_sends_and_replies(demo):
    db = Database(demo["db_path"])
    gmail.save_to_drafts(db, settings(), FakeImap().connect, [demo["due"]])
    subject = db.email(demo["due"])["subject"]
    reply = (b"From: Kim Sent <kim@example.com>\r\nSubject: Re: hi\r\nMessage-ID: <r1@example.com>\r\n"
             b"In-Reply-To: <demo-1@example.com>\r\nDate: Mon, 14 Dec 2026 09:00:00 +0000\r\n\r\n")
    imap = FakeImap(sent=[sent_message("sam@example.com", subject, "<g1@mail.gmail.com>")], inbox=[reply])
    response = app_client(demo, imap).post("/gmail/sync", data={"back": "/sent"}, follow_redirects=False)
    location = response.headers["location"]
    assert location.startswith("/sent?") and "1+sent+from+Gmail" in location and "1+new+reply" in location
    assert db.email(demo["due"])["status"] == "sent" and db.email(demo["sent"])["outcome"] == "replied"


def test_gmail_errors_are_shown_not_raised(demo):
    class Down:
        def __enter__(self):
            raise ConnectionError("no network")

        def __exit__(self, *exc):
            return False

    c = TestClient(create_app(demo["db_path"], raw_config=RAW, env={}, clock=lambda: MONDAY_10AM,
                              imap_factory=Down, gmail_links=True))
    response = c.post(f"/emails/{demo['due']}/gmail-draft", data={"back": "email"}, follow_redirects=False)
    assert "no+network" in response.headers["location"]
    assert Database(demo["db_path"]).email(demo["due"])["status"] == "approved"
    assert "no+network" in c.post("/gmail/sync", follow_redirects=False).headers["location"]


def test_gmail_buttons_hide_for_other_providers(demo):
    c = TestClient(create_app(demo["db_path"], raw_config={"sender": {"email": "a@example.com"}},
                              env={"SMTP_HOST": "smtp.example.com"}, clock=lambda: MONDAY_10AM))
    assert "Gmail" not in c.get(f"/emails/{demo['sent']}").text


def test_followups(demo):
    c = app_client(demo)
    page = c.get("/followups").text
    assert "Kim Sent" in page and "6 days" in page and "rfc822msgid" in page
    assert '<span class="count">1</span>' in c.get("/").text  # the side bar counts them
    c.post(f"/emails/{demo['sent']}/followed-up")
    assert "Kim Sent" not in c.get("/followups").text
    assert "Nothing to follow up" in app_client(demo, raw={**RAW, "outreach": {"follow_up_days": 30}}).get("/followups").text
    assert "Only a sent email" in c.post(f"/emails/{demo['due']}/followed-up", follow_redirects=True).text


def test_csv_export(demo):
    response = app_client(demo).get("/sent.csv")
    assert response.headers["content-type"].startswith("text/csv")
    lines = response.text.strip().splitlines()
    assert lines[0].startswith("id,sent_at,name,email") and "kim@example.com" in lines[1]
    assert csv_safe("=HYPERLINK(1)") == "'=HYPERLINK(1)" and csv_safe("Kim") == "Kim" and csv_safe(None) == ""


def test_overview_charts_render(demo):
    page = app_client(demo).get("/").text
    for text in ("Pipeline", "Activity by week", "Table view", "95% interval", "Too early to tell", "data-tip="):
        assert text in page
    assert page.count("<svg") >= 3


# ---- chart maths -------------------------------------------------------------------------------


def test_wilson_and_fisher():
    assert charts.wilson(0, 0) == (0.0, 0.0)
    low, high = charts.wilson(5, 10)
    assert round(low, 3) == 0.237 and round(high, 3) == 0.763
    assert charts.wilson(0, 5)[0] == 0.0 and charts.wilson(5, 5)[1] == 1.0
    assert round(charts.fisher_exact(3, 1, 1, 3), 4) == 0.4857  # the lady tasting tea
    assert charts.fisher_exact(0, 0, 0, 0) == 1.0
    assert charts.fisher_exact(10, 0, 0, 10) < 0.001


def test_experiment_verdict():
    arm = charts.Arm
    assert "No emails" in charts.experiment_verdict(arm("disclosure_late", 0, 0), arm("disclosure_early", 0, 0))
    assert "Too early" in charts.experiment_verdict(arm("disclosure_late", 2, 9), arm("disclosure_early", 1, 30))
    assert "No clear difference" in charts.experiment_verdict(arm("disclosure_late", 5, 30), arm("disclosure_early", 6, 30))
    assert "disclosure late is ahead" in charts.experiment_verdict(arm("disclosure_late", 20, 30), arm("disclosure_early", 3, 30))


def test_weeks_and_escaping():
    today = date(2026, 12, 16)  # a Wednesday
    when = lambda d: datetime(2026, 12, d, 12, 0)  # noqa: E731
    weeks = charts.weeks_of([when(14), when(15), when(7)], [when(16)], today, count=3)
    assert [w.start for w in weeks] == [date(2026, 11, 30), date(2026, 12, 7), date(2026, 12, 14)]
    assert [(w.sent, w.replies) for w in weeks] == [(0, 0), (1, 0), (2, 1)]
    svg = str(charts.funnel([("<script>alert(1)</script>", 3), ("Sent", 0)]))
    assert "<script>" not in svg and "&lt;script&gt;" in svg
    assert charts._nice_max(7) == 10 and charts._nice_max(0) == 1 and charts._nice_max(23) == 50
