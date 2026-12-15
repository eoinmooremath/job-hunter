from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from job_hunter.db import Database
from job_hunter.drafting import parse_file
from job_hunter.web import create_app
from job_hunter.web.readers import read_analysis

MONDAY_10AM = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
SENDING_ON = {"outreach": {"sending_enabled": True}, "sender": {"email": "alex@example.com", "name": "Alex Demo"}}


class StubMailer:
    def __init__(self):
        self.sent = []

    def send(self, message):
        self.sent.append(message)

    @contextmanager
    def connect(self):
        yield self


def client(demo, raw=None, mailer=None) -> TestClient:
    app = create_app(demo["db_path"], raw_config=raw if raw is not None else {},
                     mailer_factory=mailer.connect if mailer else None, env={}, clock=lambda: MONDAY_10AM)
    return TestClient(app)


def db(demo) -> Database:
    return Database(demo["db_path"])


def test_every_page_renders(demo):
    c = client(demo)
    for path in ("/", "/jobs", "/review", "/sent", "/send", f"/emails/{demo['sent']}", f"/emails/{demo['clean']}",
                 *(f"/jobs/{j}" for j in demo["jobs"])):
        response = c.get(path)
        assert response.status_code == 200, path
    assert c.get("/jobs/999").status_code == 404 and c.get("/emails/999").status_code == 404


def test_overview_shows_counts_and_the_experiment(demo):
    page = client(demo).get("/").text
    assert "jobs found" in page and "contacts found" in page and "emails sent" in page
    assert "disclosure_late" in page and "disclosure_early" in page and "Hiring manager" in page
    assert "0 of 1 (0%)" in page  # one hiring manager sent disclosure_late, no reply yet
    assert "email_verifier" in page and "0.5" in page  # credits from api_usage
    assert "off (dry run)" in page


def test_job_page_reads_the_checklist_tolerantly(demo):
    c = client(demo)
    page = c.get(f"/jobs/{demo['jobs'][0]}").text
    assert "Strong SQL" in page and "Wrote the SQL pipelines in BigQuery" in page
    assert "required" in page and "preferred" in page and "model said partly" in page
    assert "Pat Clean" in page and "pat@example.com" in page  # contacts and emails
    assert "No checklist stored" in c.get(f"/jobs/{demo['jobs'][1]}").text  # "checks" was not a list
    newer = c.get(f"/jobs/{demo['jobs'][2]}").text
    assert "Python" in newer and "preferred" in newer and "Go" in newer


def test_read_analysis_survives_bad_input():
    assert read_analysis(None).checks == []
    assert "not valid JSON" in read_analysis("{oops").error
    assert read_analysis("[1, 2]").error
    view = read_analysis('{"checks": [{"requirement": "SQL", "importance": "must have", "verdict": "met"}, 5]}')
    assert len(view.checks) == 1 and view.checks[0].required is True


def test_jobs_filter_and_links(demo):
    page = client(demo).get("/jobs?min_score=70").text
    assert "Examplify" in page and "Demo Labs" in page and "Samplesoft" not in page
    assert 'href="https://jobs.example.com/examplify"' in page


def test_editing_keeps_file_and_database_in_step(demo):
    c, email_id = client(demo), demo["clean"]
    response = c.post(f"/emails/{email_id}/decide", data={
        "action": "save", "subject": "  Data platform role  ", "body": "Hi Pat,\r\n\r\nEdited in the browser.\r\n"})
    assert response.status_code == 200 and "Saved draft" in response.text
    row = db(demo).email(email_id)
    assert (row["subject"], row["body"], row["status"]) == ("Data platform role", "Hi Pat,\n\nEdited in the browser.", "draft")
    text = Path(row["file_path"]).read_text(encoding="utf-8")
    assert text.startswith(f"# Draft {email_id}: Pat Clean") and parse_file(text) == (row["subject"], row["body"])
    # An edit made in the file by hand shows up in the queue.
    Path(row["file_path"]).write_text(text.replace("Edited in the browser.", "Edited in my editor."), encoding="utf-8")
    assert "Edited in my editor." in c.get("/review").text
    # A body line starting with # would be lost from the file, so it is refused.
    response = c.post(f"/emails/{email_id}/decide", data={"action": "save", "subject": "S", "body": "# heading\nx"})
    assert "Not saved" in response.text and db(demo).email(email_id)["body"] == "Hi Pat,\n\nEdited in the browser."


def test_approve_takes_the_edited_text(demo):
    c, email_id = client(demo), demo["clean"]
    response = c.post(f"/emails/{email_id}/decide", data={"action": "approve", "subject": "Final subject",
                                                          "body": "Hi Pat,\n\nFinal text."})
    assert "Approved draft" in response.text
    row = db(demo).email(email_id)
    assert (row["status"], row["subject"], row["body"]) == ("approved", "Final subject", "Hi Pat,\n\nFinal text.")
    assert row["scheduled_at"] is None and row["sent_at"] is None
    assert [e["kind"] for e in db(demo).events(email_id)] == ["approved"]
    assert "already approved" in c.post(f"/emails/{email_id}/decide", data={
        "action": "approve", "subject": "x", "body": "y"}).text


def test_warnings_need_the_tick(demo):
    c, email_id = client(demo), demo["warn"]
    page = c.get("/review").text
    assert "I&#39;ve checked these warnings" in page or "I've checked these warnings" in page
    assert "The number 35 appears" in page and "Wrote the SQL pipelines in BigQuery" in page
    form = {"action": "approve", "subject": "Data role at Examplify", "body": "Hi Robin,\n\nText."}
    response = c.post(f"/emails/{email_id}/decide", data=form)
    assert "tick" in response.text and db(demo).email(email_id)["status"] == "draft"
    response = c.post(f"/emails/{email_id}/decide", data={**form, "checked": "1"})
    assert "Approved draft" in response.text and db(demo).email(email_id)["status"] == "approved"
    assert db(demo).events(email_id)[0]["note"] == "warnings checked"


def test_approve_and_schedule_in_local_time(demo):
    c, email_id = client(demo), demo["clean"]
    form = {"action": "schedule", "subject": "Data role at Examplify", "body": "Hi Pat,\n\nText."}
    assert "Pick a date" in c.post(f"/emails/{email_id}/decide", data={**form, "schedule_at": ""}).text
    assert "not a date" in c.post(f"/emails/{email_id}/decide", data={**form, "schedule_at": "soon"}).text
    assert db(demo).email(email_id)["status"] == "draft"  # a bad time approves nothing
    response = c.post(f"/emails/{email_id}/decide", data={**form, "schedule_at": "2026-12-16T09:30"})
    assert "Approved draft" in response.text
    row = db(demo).email(email_id)
    expected = datetime(2026, 12, 16, 9, 30).astimezone().astimezone(timezone.utc).isoformat(timespec="seconds")
    assert (row["status"], row["scheduled_at"]) == ("approved", expected)
    assert [e["kind"] for e in db(demo).events(email_id)] == ["approved", "scheduled"]
    # Rescheduling, clearing the time, and putting it back to draft.
    c.post(f"/emails/{email_id}/schedule", data={"schedule_at": ""})
    assert db(demo).email(email_id)["scheduled_at"] is None
    c.post(f"/emails/{email_id}/unapprove")
    assert db(demo).email(email_id)["status"] == "draft"


def test_reject(demo):
    c = client(demo)
    assert "Rejected email" in c.post(f"/emails/{demo['clean']}/reject").text
    assert db(demo).email(demo["clean"])["status"] == "rejected"
    assert "Not rejected" in c.post(f"/emails/{demo['sent']}/reject").text


def test_send_button_is_a_dry_run_while_sending_is_off(demo):
    stub = StubMailer()
    c = client(demo, raw={}, mailer=stub)
    page = c.get("/send").text
    assert "off: runs are dry" in page and "Sam Due" in page
    response = c.post("/send", data={})
    assert "Dry run: 1 would be sent now" in response.text and "Dee Blocked" in response.text
    assert stub.sent == [] and db(demo).email(demo["due"])["status"] == "approved"


def test_send_due_now_sends_when_turned_on(demo):
    stub = StubMailer()
    c = client(demo, raw=SENDING_ON, mailer=stub)
    response = c.post("/send", data={"dry_run": "1"})
    assert "Dry run" in response.text and stub.sent == []
    response = c.post("/send", data={})
    assert "1 sent" in response.text and [m["To"] for m in stub.sent] == ["sam@example.com"]
    row = db(demo).email(demo["due"])
    assert row["status"] == "sent" and row["message_id"] == stub.sent[0]["Message-ID"]
    assert "Sam Due" in c.get("/sent").text


def test_outcomes_notes_and_timeline(demo):
    c, email_id = client(demo), demo["sent"]
    response = c.post(f"/emails/{email_id}/outcome", data={"outcome": "callback", "note": "Call on Thursday"})
    assert "Outcome set: Callback" in response.text
    assert db(demo).email(email_id)["outcome"] == "callback"
    c.post(f"/emails/{email_id}/note", data={"note": "Prepared notes on their data stack"})
    page = c.get(f"/emails/{email_id}").text
    for text in ("drafted", "approved", "sent", "callback: Call on Thursday", "Prepared notes on their data stack"):
        assert text in page
    assert "Callback" in c.get("/sent").text
    overview = c.get("/").text
    assert "1 of 1 (100%)" in overview  # the hiring manager on disclosure_late answered
    assert "unknown outcome" in c.post(f"/emails/{email_id}/outcome", data={"outcome": "hired"}).text
    assert "for emails that were sent" in c.post(f"/emails/{demo['clean']}/outcome", data={"outcome": "replied"}).text


def test_retry_a_failed_email(demo):
    database = db(demo)
    database.mark_send_failed(demo["due"], "SMTPRecipientsRefused: 550")
    c = client(demo)
    assert "SMTPRecipientsRefused" in c.get("/sent").text
    assert "Back in the send queue" in c.post(f"/emails/{demo['due']}/retry").text
    assert db(demo).email(demo["due"])["status"] == "approved"
    assert "Only a failed" in c.post(f"/emails/{demo['due']}/retry").text


@pytest.mark.parametrize("path", ["/emails/1/decide", "/emails/1/reject", "/emails/1/outcome"])
def test_get_on_actions_is_not_allowed(demo, path):
    assert client(demo).get(path).status_code in (404, 405)
