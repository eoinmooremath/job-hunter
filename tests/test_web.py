import re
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
    assert "jobs found" in page.lower() and "contacts found" in page.lower() and "emails sent" in page.lower()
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
    assert ">Examplify</a>" in page and ">Demo Labs</a>" in page and ">Samplesoft</a>" not in page
    assert 'href="https://jobs.example.com/examplify"' in page


def test_emails_link_to_the_real_posting(demo):
    c = client(demo)
    for page in (c.get("/review").text, c.get(f"/emails/{demo['sent']}").text, c.get("/sent").text):
        assert 'class="posting-link" href="https://jobs.example.com/' in page


def test_review_cards_show_who_the_person_is_and_filter_by_company(demo):
    conn = db(demo).conn
    pat = conn.execute("SELECT id FROM contacts WHERE name = 'Pat Clean'").fetchone()["id"]
    conn.execute("UPDATE contacts SET linkedin_url = 'https://www.linkedin.com/in/pat-clean', "
                 "rank_reason = 'Leads the data team' WHERE id = ?", (pat,))
    conn.commit()
    leads_dir = Path(demo["db_path"]).parent / "leads"
    leads_dir.mkdir(exist_ok=True)
    (leads_dir / f"{pat}-pat-clean.md").write_text(
        "---\ncontact_id: {0}\nidentity: confirmed\n---\n\n# Pat Clean, Examplify\n\nRuns data at Examplify.\n\n"
        "## Sources\n- [S1] https://www.linkedin.com/in/pat-clean (LinkedIn profile)\n"
        "- [S2] https://blog.example.com/pat (Pat's blog post)\n".format(pat), encoding="utf-8")
    c = client(demo)
    page = c.get("/review").text
    assert 'href="https://www.linkedin.com/in/pat-clean"' in page and "Leads the data team" in page
    assert 'href="https://jobs.example.com/examplify"' in page and f'href="/leads/{pat}"' in page
    assert "Runs data at Examplify." in page and "Pat&#39;s blog post" in page or "Pat's blog post" in page
    assert "no LinkedIn found" in page  # the other demo contacts have none
    only = c.get("/review?company=Examplify").text.split("Approved, waiting to send")[0]
    assert "Pat Clean" in only and "Robin Warn" in only and "Sam Due" not in only and "at Examplify, of" in only
    brief = c.get(f"/leads/{pat}").text
    assert "Runs data at Examplify." in brief and 'href="https://blog.example.com/pat"' in brief
    assert c.get("/leads/999").status_code == 404
    jobs = c.get("/jobs?company=Samplesoft").text
    assert "Analytics Engineer" in jobs and ">Examplify<" not in jobs


def test_review_cards_prepare_and_fill_the_application(demo):
    store = db(demo)
    draft = store.emails("draft")[0]
    job_id = draft["job_id"]
    built, opened = [], []
    c = TestClient(create_app(demo["db_path"], raw_config={}, env={}, clock=lambda: MONDAY_10AM,
                              fill_launcher=opened.append,
                              build_launcher=lambda j: built.append(j) or Path("build.log")))
    card = c.get("/review").text.split(f'id="email-{draft["id"]}"')[1].split("<article")[0]
    assert f'action="/jobs/{job_id}/apply"' in card and "Prepare the application" in card
    made = c.post(f"/jobs/{job_id}/apply", data={"back": "review", "email_id": draft["id"]}, follow_redirects=False)
    assert made.headers["location"].startswith("/review?msg=") and made.headers["location"].endswith(
        f"#email-{draft['id']}") and built == [job_id]
    app_id = store.add_application(job_id, "greenhouse", "https://jobs.example.com/x",
                                   "https://jobs.example.com/x/apply", "", "", "", "{}")
    card = c.get("/review").text.split(f'id="email-{draft["id"]}"')[1].split("<article")[0]
    assert f'action="/applications/{app_id}/fill"' in card and "Open and fill the application" in card
    again = c.post(f"/jobs/{job_id}/apply", data={"back": "review"}, follow_redirects=False)
    assert "err=" in again.headers["location"] and built == [job_id]  # one packet per job
    filled = c.post(f"/applications/{app_id}/fill", data={"back": "review", "email_id": draft["id"]},
                    follow_redirects=False)
    assert filled.headers["location"].startswith("/review?msg=") and opened == [app_id]
    assert c.post("/jobs/999/apply").status_code == 404


def test_a_review_card_shows_every_role_its_email_names(demo):
    store = db(demo)
    draft = store.emails("draft")[0]
    other = next(j for j in demo["jobs"] if j != draft["job_id"])
    store.conn.execute("UPDATE emails SET also_jobs = ? WHERE id = ?", (f"[{other}]", draft["id"]))
    store.conn.commit()
    card = client(demo).get("/review").text.split(f'id="email-{draft["id"]}"')[1].split("<article")[0]
    assert f'href="/jobs/{other}"' in card and "one email, 2 roles" in card


def test_campaign_page_shows_versions_settings_and_results(demo):
    raw = {"outreach": {"variants": ["disclosure_early"], "closing": "Happy to talk.", "max_words": 180},
           "sender": {"name": "Alex Demo", "phone": "555-0100", "process_url": "https://example.com/how"}}
    page = client(demo, raw=raw).get("/campaign").text
    assert "disclosure early" in page and "disclosure late" in page and "in use" in page and ">off<" in page
    assert "Happy to talk. You can reach me on 555-0100." in page and "The code is at https://example.com/how" in page
    assert "180 words" in page and "0 of 1 (0%)" in page  # the sent hiring-manager email, as on the overview
    # early: opening, disclosure, fit; late: opening, fit, disclosure
    late, early = page.split("<h2>Results</h2>")[0].split('class="chart-card variant-card"')[1:]  # late first
    assert late.index("<b>Fit</b>") < late.index("<b>Disclosure</b>")
    assert early.index("<b>Disclosure</b>") < early.index("<b>Fit</b>")
    assert 'href="/campaign"' in client(demo).get("/").text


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


# ---- extras: file guard, interrupted sends, newer checklist fields, demo, serve ------------


def test_an_edit_made_on_disk_after_the_page_opened_is_not_overwritten(demo):
    c = client(demo)
    email_id = demo["clean"]
    page = c.get("/review").text
    fingerprint = re.search(rf'id="email-{email_id}".*?name="file_hash" value="([0-9a-f]+)"', page, re.S).group(1)
    path = Path(db(demo).email(email_id)["file_path"])
    path.write_text(path.read_text(encoding="utf-8") + "\nEdited in my editor.\n", encoding="utf-8")
    response = c.post(f"/emails/{email_id}/decide", data={"action": "approve", "subject": "From the browser",
                                                         "body": "Hi,\n\nBrowser text.", "file_hash": fingerprint})
    assert "edited on disk" in response.text
    assert path.read_text(encoding="utf-8").endswith("Edited in my editor.\n")
    assert db(demo).email(email_id)["status"] == "draft"
    # With the fresh fingerprint the edit goes through.
    fresh = re.search(rf'id="email-{email_id}".*?name="file_hash" value="([0-9a-f]+)"', c.get("/review").text,
                      re.S).group(1)
    c.post(f"/emails/{email_id}/decide", data={"action": "save", "subject": "From the browser",
                                               "body": "Hi,\n\nBrowser text.", "file_hash": fresh})
    assert parse_file(path.read_text(encoding="utf-8")) == ("From the browser", "Hi,\n\nBrowser text.")


def test_an_interrupted_send_can_be_settled_from_its_page(demo):
    c = client(demo)
    Database(demo["db_path"]).claim_for_sending(demo["due"])
    page = c.get(f"/emails/{demo['due']}").text
    assert "stopped before recording the result" in page
    assert "sending" in c.get("/sent").text
    c.post(f"/emails/{demo['due']}/resolve", data={"sent": "0"})
    assert db(demo).email(demo["due"])["status"] == "failed"
    assert "Only an email left" in c.post(f"/emails/{demo['due']}/resolve", data={"sent": "1"}).text


def test_newer_checklist_fields_are_shown(demo):
    view = read_analysis('{"checks": [{"requirement": "Python", "required": true, "verdict": "met", '
                         '"skill": "Python", "too_few_years": true, "area": "software", "score": null}]}')
    [check] = view.checks
    assert check.skill == "Python" and check.extra == {"too few years": "yes", "area": "software"}
    d = Database(demo["db_path"])
    d.conn.execute("UPDATE job_analysis SET analysis_json = ? WHERE job_id = ?", (
        '{"checks": [{"requirement": "Python", "required": true, "verdict": "met", "skill": "Python 3", '
        '"too_few_years": true}]}', demo["jobs"][0]))
    d.conn.commit()
    page = client(demo).get(f"/jobs/{demo['jobs'][0]}").text
    assert "Python 3" in page and "too few years" in page


def test_the_demo_renders_and_cannot_send(tmp_path):
    from job_hunter.web.demo import demo_raw_config, seed_demo

    app = create_app(seed_demo(tmp_path), raw_config=demo_raw_config(tmp_path), env={}, banner="Demo data")
    c = TestClient(app)
    for path in ("/", "/jobs", "/review", "/sent", "/send", *(f"/jobs/{i}" for i in range(1, 7)),
                 *(f"/emails/{i}" for i in range(1, 13))):
        response = c.get(path)
        assert response.status_code == 200, path
        assert "Demo data" in response.text
    assert "stopped before recording the result" in c.get("/emails/11").text
    page = c.post("/send", data={}).text
    assert "Dry run" in page
    assert Database(tmp_path / "demo.db").email_status_counts().get("sent") == 3


def test_serve_binds_to_localhost_only_and_checks_the_port(monkeypatch, tmp_path, capsys):
    import socket

    from job_hunter import cli

    calls = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **kwargs: calls.update(kwargs))
    monkeypatch.chdir(tmp_path)  # no config.yaml here: the demo needs none
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free_port = probe.getsockname()[1]
    assert cli.main(["serve", "--demo", "--port", str(free_port)]) == 0
    assert calls == {"host": "127.0.0.1", "port": free_port, "log_level": "warning"}
    assert "--host" not in cli.build_parser().format_help()
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        assert cli.main(["serve", "--demo", "--port", str(busy.getsockname()[1])]) == 1
    assert "already in use" in capsys.readouterr().out

