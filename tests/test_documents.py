"""Resumes and cover letters as email attachments: versions, diffs, PDFs, approval and sending."""

import email
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from job_hunter import documents
from job_hunter.cover_letters import CoverLetterDraft
from job_hunter.db import Database
from job_hunter.models import Match
from job_hunter.sending import SendingSettings, send_due
from job_hunter.web import create_app

MONDAY_10AM = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
RESUME = "# Alex Demo\n\n## Experience\n- Wrote the SQL pipelines in BigQuery\n- Built data platforms – 2021–2024\n"


@pytest.fixture
def setup(demo, tmp_path):
    """The shared demo database plus a resume on disk listed as `ai_engineer` (the demo emails' resume)."""
    folder = tmp_path / "resumes"
    folder.mkdir()
    (folder / "ai_engineer.md").write_text(RESUME, encoding="utf-8")
    (folder / "lead.md").write_text(RESUME.replace("Alex Demo", "Alex Demo, Lead"), encoding="utf-8")
    raw = {"sender": {"email": "alex@example.com", "name": "Alex Demo"},
           "outreach": {"sending_enabled": True},
           "resumes": [{"name": "ai_engineer", "path": str(folder / "ai_engineer.md"), "title": "AI Engineer"},
                       {"name": "lead", "path": str(folder / "lead.md")}]}
    return demo, raw, folder


class StubMailer:
    def __init__(self):
        self.sent = []

    def send(self, message):
        self.sent.append(message)

    @contextmanager
    def connect(self):
        yield self


class StubBackend:
    def __init__(self):
        self.calls = []

    def ask(self, model, system, user, schema, temperature=0.0):
        self.calls.append((model, system, user))
        return CoverLetterDraft(
            matches=[Match(need="SQL", resume_quote="Wrote the SQL pipelines in BigQuery")],
            opening="I am applying for the Data Engineer role at Examplify.",
            body=["I wrote the SQL pipelines in BigQuery and built data platforms."],
            closing="I would welcome a conversation.")


def client(demo, raw, **kwargs) -> TestClient:
    return TestClient(create_app(demo["db_path"], raw_config=raw, env={}, clock=lambda: MONDAY_10AM, **kwargs))


def form_for(c: TestClient, email_id: int) -> dict:
    page = c.get("/review").text
    card = page[page.index(f'id="email-{email_id}"'):]
    card = card[:card.index("</article>")]
    subject = re.search(r'name="subject" value="([^"]*)"', card).group(1)
    body = re.search(r'<textarea name="body"[^>]*>(.*?)</textarea>', card, re.S).group(1)
    return {"subject": subject.replace("&#39;", "'"), "body": body.replace("&#39;", "'"),
            "file_hash": re.search(r'name="file_hash" value="([^"]*)"', card).group(1), "attachments_form": "1"}


# ---- documents ----------------------------------------------------------------------------------


def test_resume_sources_are_read_tolerantly(setup):
    _, raw, folder = setup
    assert [r.name for r in documents.resume_sources(raw)] == ["ai_engineer", "lead"]
    assert documents.resume_sources({})[0].name == "default"
    assert documents.resume_sources({"resumes": ["junk", {"name": "x"}]})[0].name == "default"
    (folder / "lead.pdf").write_bytes(b"%PDF-1.4 my own")
    assert documents.resume_named(raw, "lead").pdf.name == "lead.pdf"


def test_versions_and_pdfs(setup):
    demo, raw, _ = setup
    db = Database(demo["db_path"])
    doc = documents.create(db, "resume", "ai_engineer v2", RESUME + "- Mentored two engineers\n",
                           based_on="profile:ai_engineer")
    assert documents.version_name(db, "ai_engineer v2") == "ai_engineer v3"
    assert documents.version_name(db, "lead") == "lead v2"
    with pytest.raises(ValueError):
        documents.create(db, "resume", "empty", "  ")
    with pytest.raises(ValueError):
        documents.create(db, "poem", "x", "y")
    data, name = documents.pdf_for(db, raw, f"doc:{doc}")
    assert data.startswith(b"%PDF") and name == "ai_engineer v2"
    data, _ = documents.pdf_for(db, raw, "profile:ai_engineer")
    assert data.startswith(b"%PDF")
    with pytest.raises(ValueError, match="no resume called"):
        documents.pdf_for(db, raw, "profile:nope")
    assert "&lt;script&gt;" in documents.to_html("<script>alert(1)</script>")


def test_diff_marks_lines_and_words():
    lines, counts = documents.diff("# Alex\nBuilt data platforms\nOld line\nSame",
                                   "# Alex\nBuilt reliable data platforms\nSame\nNew line")
    kinds = [line.kind for line in lines]
    assert kinds.count("changed") == 1 and counts == {"added": 1, "removed": 1, "changed": 1}
    changed = next(line for line in lines if line.kind == "changed")
    assert changed.html == "Built<ins> reliable</ins> data platforms"
    same, _ = documents.diff("a <b>", "a <b>")
    assert same[0].html == "a &lt;b&gt;"


# ---- choosing, approving, sending ----------------------------------------------------------------


def test_the_suggested_resume_is_preselected_and_attached_on_approval(setup):
    demo, raw, _ = setup
    c = client(demo, raw)
    page = c.get("/review").text
    assert "ai_engineer (config.yaml)  · suggested" in page
    email_id = demo["clean"]
    response = c.post(f"/emails/{email_id}/decide", data={**form_for(c, email_id), "action": "approve",
                                                         "attach_resume": "profile:ai_engineer", "attach_cover": ""},
                      follow_redirects=False)
    assert "Approved" in response.headers["location"]
    db = Database(demo["db_path"])
    chosen = documents.choices(db, email_id)
    assert set(chosen) == {"resume"} and chosen["resume"]["filename"] == "Alex Demo - Resume.pdf"
    path = Path(chosen["resume"]["file_path"])
    assert path.is_file() and path.read_bytes().startswith(b"%PDF")
    assert c.get(f"/emails/{email_id}/attachments/resume.pdf").content.startswith(b"%PDF")
    assert "Alex Demo - Resume.pdf" in c.get(f"/emails/{email_id}").text


def test_sending_attaches_the_approved_pdfs(setup):
    demo, raw, _ = setup
    db = Database(demo["db_path"])
    cover = documents.create(db, "cover_letter", "Cover · Samplesoft", "Dear Sam,\n\nHello.\n\nAlex")
    for kind, ref in (("resume", "profile:lead"), ("cover_letter", f"doc:{cover}")):
        documents.choose(db, raw, demo["due"], kind, ref)
    assert "chosen but not prepared" in documents.unprepared(db, demo["due"])
    mailer = StubMailer()
    report = send_due(db, SendingSettings.from_raw(raw), mailer.connect, now=MONDAY_10AM)
    blocked = {b.email_id: b.detail for b in report.blocked}
    assert mailer.sent == [] and "not prepared" in blocked[demo["due"]]  # never without what was approved
    assert documents.finalize(db, raw, demo["due"], "Alex Demo", Path(demo["db_path"]).parent / "attachments") == []
    report = send_due(db, SendingSettings.from_raw(raw), mailer.connect, now=MONDAY_10AM)
    [message] = mailer.sent
    names = [part.get_filename() for part in message.iter_attachments()]
    assert names == ["Alex Demo - Resume.pdf", "Alex Demo - Cover letter.pdf"]
    assert all(part.get_content_type() == "application/pdf" for part in message.iter_attachments())
    assert message.get_body(("plain",)).get_content().startswith("Hi Sam")


def test_a_missing_attachment_file_blocks_sending(setup):
    demo, raw, _ = setup
    db = Database(demo["db_path"])
    documents.choose(db, raw, demo["due"], "resume", "profile:lead")
    documents.finalize(db, raw, demo["due"], "Alex Demo", Path(demo["db_path"]).parent / "attachments")
    Path(documents.choices(db, demo["due"])["resume"]["file_path"]).unlink()
    mailer = StubMailer()
    report = send_due(db, SendingSettings.from_raw(raw), mailer.connect, now=MONDAY_10AM)
    assert mailer.sent == [] and "missing" in {b.email_id: b.detail for b in report.blocked}[demo["due"]]


def test_no_resume_is_remembered_and_placeholders_block_approval(setup):
    demo, raw, _ = setup
    c = client(demo, raw)
    email_id = demo["clean"]
    c.post(f"/emails/{email_id}/decide", data={**form_for(c, email_id), "action": "save", "attach_resume": "",
                                              "attach_cover": ""})
    card = c.get("/review").text
    card = card[card.index(f'id="email-{email_id}"'):]
    assert '<option value="">No resume</option>' in card and 'selected>ai_engineer' not in card[:4000]
    db = Database(demo["db_path"])
    letter = documents.create(db, "cover_letter", "Draft", documents.cover_letter_template(
        {"name": "Alex Demo"}, "Pat Clean", "Examplify", "Data Engineer"))
    response = c.post(f"/emails/{email_id}/decide", data={**form_for(c, email_id), "action": "approve",
                                                         "attach_resume": "", "attach_cover": f"doc:{letter}"},
                      follow_redirects=True)
    assert "placeholder" in response.text and db.email(email_id)["status"] == "draft"


# ---- editor, preview, diff pages ------------------------------------------------------------------


def test_editor_saves_a_new_version_and_chooses_it(setup):
    demo, raw, folder = setup
    c = client(demo, raw)
    page = c.get(f"/documents/new?kind=resume&base=profile:ai_engineer&email={demo['clean']}").text
    assert "Wrote the SQL pipelines in BigQuery" in page and "ai_engineer Examplify v2" in page
    response = c.post("/documents", data={"kind": "resume", "name": "ai_engineer Examplify v2",
                                          "markdown": RESUME + "- Led the migration to dbt\n",
                                          "base": "profile:ai_engineer", "email": str(demo["clean"]),
                                          "job_specific": "1"}, follow_redirects=False)
    assert response.headers["location"].startswith("/review")
    db = Database(demo["db_path"])
    [doc] = documents.listing(db, "resume")
    assert doc["job_id"] == db.email(demo["clean"])["job_id"] and doc["based_on"] == "profile:ai_engineer"
    assert documents.choices(db, demo["clean"])["resume"]["ref"] == f"doc:{doc['id']}"
    assert (folder / "ai_engineer.md").read_text(encoding="utf-8") == RESUME  # the original is untouched
    diff = c.get(f"/documents/{doc['id']}/diff").text
    assert "1 added" in diff and "Led the migration to dbt" in diff
    assert "Changes from ai_engineer (from config.yaml)" in c.get(f"/documents/{doc['id']}").text
    assert c.post("/documents/preview", data={"markdown": "## Hi\n<b>x</b>"}).text == "<h2>Hi</h2>\n<p>&lt;b&gt;x&lt;/b&gt;</p>"
    assert c.get(f"/documents/pdf?ref=doc:{doc['id']}").headers["content-type"] == "application/pdf"
    assert c.get("/documents/pdf?ref=profile:nope").status_code == 404
    lib = c.get("/documents").text
    assert "ai_engineer Examplify v2" in lib and "Resume versions" in lib


def test_cover_letter_template_and_model_draft(setup):
    demo, raw, _ = setup
    page = client(demo, raw).get(f"/documents/new?kind=cover_letter&email={demo['clean']}").text
    assert "Dear Pat," in page and "Data Engineer role at Examplify" in page
    assert "Draft with the model" in page
    backend = StubBackend()
    c = client(demo, raw, writer_factory=lambda: (backend, "writer-model"))
    page = c.post("/documents/draft-cover", data={"email": demo["clean"]}).text
    assert "Drafted by the local model" in page and "I would welcome a conversation." in page
    model, system, user = backend.calls[0]
    assert model == "writer-model" and "<resume>" in system and "alex@example.com" not in system + user
    broken = client(demo, raw, writer_factory=lambda: (_ for _ in ()).throw(ConnectionError("no ollama")))
    assert "no ollama" in broken.post("/documents/draft-cover", data={"email": demo["clean"]}).text
