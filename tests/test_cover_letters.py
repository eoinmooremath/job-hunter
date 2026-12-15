"""Structured cover letters: the material gathered, the letter assembled, the checks, the dashboard.

Everything here is made up (example.com, a fictional person); the model is a stub."""

import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from job_hunter import documents
from job_hunter.cover_letters import (
    CoverLetterDraft, Paragraph, assemble, check, gather, prompt, salutation, sender_details, write_cover_letter,
)
from job_hunter.db import Database
from job_hunter.llm import LLMError
from job_hunter.models import Candidate, JobPosting
from job_hunter.web import create_app

TODAY = date(2026, 12, 15)
RESUME = """# Sam Example
## Experience
### Data Scientist, Northwind Payments (2022 – present)
- Built the churn model in Python that cut monthly churn from 4.1% to 3.2%
- Designed the experimentation framework six product teams use
### Founder, Example Dataset Project (2019 – 2022)
- Published an open dataset with 110,000+ downloads
## Education
- Ph.D. in Mathematics, Example University
- Taught fifteen years of university mathematics to mixed audiences
"""
SKILLS = """
skills:
  - id: python
    name: Python
    level: core
    years: 4
    areas: [software, data]
    links:
      - quote: Built the churn model in Python that cut monthly churn from 4.1% to 3.2%
      - quote: A line that is only in another resume version
  - id: experiments
    name: Experimentation
    level: core
    years: 4
    areas: [data]
    evidence: Designed the experimentation framework six product teams use
  - id: datasets
    name: Open data
    level: working
    years: 3
    areas: [data]
    links: [{quote: "Published an open dataset with 110,000+ downloads", what: "Founder, 2019 to 2022"}]
  - id: teaching
    name: Teaching
    level: expert
    years: 15
    areas: [communication]
    links: [{quote: "Taught fifteen years of university mathematics to mixed audiences"}]
  - {id: broken}
not_a_list: 3
"""
BRIEF = """---
contact_id: 1
name: Dana Lee
company: Northwind Analytics
identity: confirmed
---
## Who they are
- Director of data science [S1]

## The company
- Northwind Analytics builds forecasting tools for regional grocers [S2]
- It announced a planning product for small stores in 2026 [S3]

## Sources
[S1] https://example.com/team
[S2] https://northwind.example.com/about About page
[S3] https://example.com/press/planning Press release
"""
CHECKS = [
    {"requirement": "Strong Python", "required": True, "verdict": "met", "skill": "python",
     "evidence": "Built the churn model in Python that cut monthly churn from 4.1% to 3.2%"},
    {"requirement": "Experiment design", "required": True, "verdict": "partly", "skill": "experiments"},
    {"requirement": "Public data work", "required": False, "verdict": "met", "skill": "datasets"},
    {"requirement": "Kubernetes", "required": True, "verdict": "missing", "skill": ""},
    "not a check",
]


@pytest.fixture
def world(tmp_path):
    db = Database(tmp_path / "data" / "jobs.db")
    resume_path = tmp_path / "resumes" / "standard.md"
    resume_path.parent.mkdir()
    resume_path.write_text(RESUME, encoding="utf-8")
    (tmp_path / "skills.yaml").write_text(SKILLS, encoding="utf-8")
    job_id, _ = db.upsert_job(JobPosting(source="t", source_id="1", company="Northwind Analytics",
                                         title="Senior Data Scientist", location="Remote, US",
                                         url="https://jobs.example.com/1", company_domain="northwind.example.com",
                                         description="We forecast demand for grocers. 4.1% is a number in the posting."))
    analysis = {"summary": "Forecasting for grocers.", "must_haves": ["Strong Python"], "checks": CHECKS}
    db.conn.execute("INSERT INTO job_analysis (job_id, model, fit_score, analysis_json, created_at, resume) "
                    "VALUES (?, 'm', 80, ?, '2026-12-01T00:00:00+00:00', 'standard')", (job_id, json.dumps(analysis)))
    db.conn.commit()
    db.save_contact(job_id, Candidate(name="Dana Lee", title="Director", email="dana@example.com",
                                      email_status="valid"), "hiring_manager", 90, "", "hunter")
    contact_id = db.conn.execute("SELECT id FROM contacts").fetchone()[0]
    (tmp_path / "data" / "leads").mkdir()
    (tmp_path / "data" / "leads" / f"{contact_id}-dana-lee.md").write_text(BRIEF, encoding="utf-8")
    raw = {"skills_path": str(tmp_path / "skills.yaml"),
           "resumes": [{"name": "standard", "path": str(resume_path), "title": "Data Scientist"}],
           "sender": {"name": "Sam Example", "credentials": "Ph.D.", "email": "sam@example.com",
                      "phone": "555 0100", "github_url": "https://github.com/example", "city": "Springfield",
                      "linkedin_url": "https://example.com/in/sam", "address": "1 Example Street"}}
    return db, raw, job_id, contact_id


def good_draft(**overrides) -> CoverLetterDraft:
    base = dict(
        opening="I am applying for the Senior Data Scientist role at Northwind Analytics, where forecasting tools "
                "for regional grocers are close to the churn and planning models I build.",
        opening_source="S2",
        main_proof=Paragraph(text="Your first requirement is strong Python: I built the churn model in Python that "
                                  "cut monthly churn from 4.1% to 3.2%.",
                             resume_quotes=["Built the churn model in Python that cut monthly churn from 4.1% to 3.2%"]),
        second_proof=Paragraph(text="I also designed the experimentation framework six product teams use.",
                               resume_quotes=["Designed the experimentation framework six product teams use"]),
        communication=Paragraph(text="My Ph.D. and fifteen years of teaching taught me to explain technical work to "
                                     "mixed audiences.",
                                resume_quotes=["Taught fifteen years of university mathematics to mixed audiences"]),
        closing="I would bring careful modelling to your team and would welcome a conversation.",
    )
    return CoverLetterDraft(**{**base, **overrides})


class StubBackend:
    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.calls = answer or good_draft(), error, []

    def ask(self, model, system, user, schema, temperature=0.0):
        self.calls.append({"model": model, "system": system, "user": user, "schema": schema})
        if self.error:
            raise self.error
        return self.answer


# ---- material ----------------------------------------------------------------------------------------


def test_gather_takes_linked_quotes_found_in_the_chosen_resume(world):
    db, raw, job_id, contact_id = world
    material = gather(db, raw, job_id, contact_id)
    assert [r.text for r in material.requirements][:2] == ["Strong Python", "Experiment design"]
    python = material.requirements[0]
    assert python.quotes == ["Built the churn model in Python that cut monthly churn from 4.1% to 3.2%"]
    assert material.requirements[-1].text == "Public data work"  # preferred comes after required
    assert material.communication == ["Taught fifteen years of university mathematics to mixed audiences"]
    assert material.company_facts[0] == ("S2", "Northwind Analytics builds forecasting tools for regional grocers")
    assert {s.id for s in material.sources} == {"W", "P", "S2", "S3"}  # S1 is about the person, not the company
    assert material.contact_name == "Dana Lee" and material.notes == []


def test_without_a_brief_or_skills_the_posting_is_all_there_is(world, tmp_path):
    db, raw, job_id, _ = world
    for path in (tmp_path / "data" / "leads").iterdir():
        path.unlink()
    material = gather(db, {**raw, "skills_path": str(tmp_path / "none.yaml")}, job_id)
    assert material.company_facts == [("P", "Forecasting for grocers.")]
    assert any("No lead brief" in n for n in material.notes) and any("No skills list" in n for n in material.notes)
    # The checklist's own evidence still counts when it is in the resume.
    assert material.requirements[0].quotes == ["Built the churn model in Python that cut monthly churn from 4.1% to 3.2%"]


def test_the_prompt_carries_material_but_no_contact_details(world):
    db, raw, job_id, contact_id = world
    material = gather(db, raw, job_id, contact_id)
    backend = StubBackend()
    write_cover_letter(backend, "writer", material, raw, today=TODAY, self_title="Data Scientist")
    call = backend.calls[0]
    assert '"Designed the experimentation framework six product teams use"' in call["user"]
    assert "[S2] Northwind Analytics builds forecasting tools" in call["user"]
    assert "Kubernetes" in call["user"] and "do not claim it" in call["user"]
    assert "<resume>" in call["system"] and "communication" in call["system"].lower()
    everything = call["system"] + call["user"]
    for private in ("sam@example.com", "555 0100", "1 Example Street", "github.com/example"):
        assert private not in everything


# ---- the letter ----------------------------------------------------------------------------------------


def test_a_grounded_letter_has_the_fixed_structure_and_no_warnings(world):
    db, raw, job_id, contact_id = world
    letter = write_cover_letter(StubBackend(), "writer", gather(db, raw, job_id, contact_id), raw, today=TODAY)
    assert letter.warnings == []
    parts = letter.markdown.strip().split("\n\n")
    assert parts[0] == "# Sam Example, Ph.D."
    assert parts[1] == ("sam@example.com · 555 0100 · https://github.com/example · https://example.com/in/sam · "
                        "Springfield")
    assert "1 Example Street" not in letter.markdown  # the street address is off unless asked for
    assert parts[2] == "December 15, 2026"
    assert parts[3] == "Dear Dana Lee and the Northwind Analytics Hiring Team,"
    assert parts[4].startswith("I am applying for the Senior Data Scientist role")
    assert parts[-2:] == ["Sincerely,", "Sam Example"] and len(parts) == 11
    assert {s["id"] for s in letter.sources} == {"S2", "W", "P"}
    assert "Taught fifteen years of university mathematics to mixed audiences" in letter.evidence
    assert documents.page_count(letter.markdown) == 1


def test_header_options_and_salutations():
    raw = {"sender": {"name": "Sam Example", "address": "1 Example Street", "email": "sam@example.com"},
           "cover_letter": {"include_address": True}}
    details = sender_details(raw)
    markdown = assemble(good_draft(), details, "", "Acme", TODAY)
    assert markdown.startswith("# Sam Example\n\n1 Example Street  \nsam@example.com\n\n")
    assert "1 Example Street<br />" in documents.to_html(markdown)
    assert salutation("", "Acme") == "Dear Hiring Team at Acme,"
    assert salutation(" Dana  Lee ", "Acme") == "Dear Dana Lee and the Acme Hiring Team,"
    assert sender_details({"cover_letter": {"include_address": "yes"}, "sender": {"address": "x"}})["address"] == ""


def test_checks_catch_what_the_old_letters_got_wrong(world):
    db, raw, job_id, contact_id = world
    material = gather(db, raw, job_id, contact_id)
    draft = good_draft(
        opening_source="S9",
        main_proof=Paragraph(text="I lead Konvex, whose dataset has 50,000 downloads.",
                             resume_quotes=["I lead the Konvex engineering team"]),
        communication=Paragraph(text="My fifteen years of teaching are fifteen years of engineering experience.",
                                resume_quotes=[]),
        closing="I would like to express my interest; I am passionate about this.",
    )
    letter = write_cover_letter(StubBackend(draft), "writer", material, raw, today=TODAY)
    text = "\n".join(letter.warnings)
    assert 'not found in your resume: "I lead the Konvex engineering team"' in text
    assert "The number 50000 is in the letter" in text
    assert "cites S9, which is not one of the sources" in text
    assert "Paragraph 4 should present the Ph.D. and teaching as communication" in text
    assert "no resume line for paragraph 4" in text
    assert '"express my interest"' in text and '"passionate"' in text


def test_length_page_and_placeholders(world):
    db, raw, job_id, contact_id = world
    material = gather(db, raw, job_id, contact_id)
    long = " ".join(["I designed the experimentation framework six product teams use."] * 90)
    letter = write_cover_letter(StubBackend(good_draft(second_proof=Paragraph(
        text=long, resume_quotes=["Designed the experimentation framework six product teams use"]),
        closing="Thanks, <hiring manager>. Sincerely, Sam")), "writer", material, raw, today=TODAY)
    text = "\n".join(letter.warnings)
    assert "keep it to about 350" in text and "pages as a PDF" in text and "placeholder" in text
    assert "<hiring manager>" not in letter.markdown and "Sincerely, Sam" not in letter.markdown


def test_a_linked_line_from_another_resume_is_flagged(world):
    db, raw, job_id, contact_id = world
    material = gather(db, raw, job_id, contact_id)
    draft = good_draft(second_proof=Paragraph(text="I published an open dataset.",
                                              resume_quotes=["Ph.D. in Mathematics, Example University"]))
    warnings = check(draft, write_cover_letter(StubBackend(draft), "w", material, raw, today=TODAY).markdown, material)
    assert any("is in your resume but is not a line linked" in w for w in warnings)


def test_model_errors_propagate(world):
    db, raw, job_id, _ = world
    with pytest.raises(LLMError):
        write_cover_letter(StubBackend(error=LLMError("down")), "w", gather(db, raw, job_id), raw)


# ---- the dashboard ---------------------------------------------------------------------------------------


def app_client(world, backend) -> TestClient:
    db, raw, _, _ = world
    return TestClient(create_app(db.path, raw_config=raw, env={},
                                 clock=lambda: datetime(2026, 12, 15, 10, tzinfo=timezone.utc),
                                 writer_factory=lambda: (backend, "writer-model")))


def test_write_review_edit_approve_and_use(world):
    db, raw, job_id, contact_id = world
    backend = StubBackend(good_draft(closing="I am excited to talk."))
    c = app_client(world, backend)
    assert "Write cover letter" in c.get(f"/jobs/{job_id}").text
    response = c.post(f"/jobs/{job_id}/cover-letter", data={"contact_id": str(contact_id)}, follow_redirects=False)
    location = response.headers["location"]
    assert location.startswith("/documents/") and backend.calls[0]["model"] == "writer-model"
    doc_id = int(location.split("/")[2].split("?")[0])
    doc = documents.get(db, doc_id)
    assert (doc["kind"], doc["job_id"], doc["status"], doc["based_on"]) == ("cover_letter", job_id, "draft", "model")
    page = c.get(f"/documents/{doc_id}").text
    assert "excited" in page and "checked these" in page and "About page" in page
    # Not usable before approval, and approval needs the tick when there are warnings.
    assert documents.packet_for_job(db, raw, job_id).keys() == {"resume"}
    assert "checked these" in c.post(f"/documents/{doc_id}/approve", follow_redirects=True).text
    assert documents.get(db, doc_id)["status"] == "draft"
    c.post(f"/documents/{doc_id}/approve", data={"checked": "1"})
    assert documents.get(db, doc_id)["status"] == "approved"
    packet = documents.packet_for_job(db, raw, job_id)
    assert packet["cover_letter"][0].startswith(b"%PDF") and packet["resume"][0].startswith(b"%PDF")
    # An edit is a new draft version, re-checked, with the sources carried over.
    edited = documents.get(db, doc_id)["markdown"].replace("excited to talk", "glad to talk about 99 models")
    c.post("/documents", data={"kind": "cover_letter", "name": "Cover letter · Northwind Analytics v2",
                               "markdown": edited, "base": f"doc:{doc_id}"})
    new = documents.latest_cover_letter(db, job_id, approved_only=False)
    assert new["id"] != doc_id and new["status"] == "draft" and new["job_id"] == job_id
    warnings = documents.json_list(new["warnings"])
    assert any("99" in w for w in warnings) and any("Edited by hand" in w for w in warnings)
    assert {s["id"] for s in documents.json_list(new["sources"])} == {"S2", "W", "P"}
    assert documents.latest_cover_letter(db, job_id)["id"] == doc_id  # the approved one is still what is used


def test_writing_failures_are_shown(world):
    db, raw, job_id, _ = world
    c = app_client(world, StubBackend(error=LLMError("model not pulled")))
    response = c.post(f"/jobs/{job_id}/cover-letter", follow_redirects=False)
    assert "model+not+pulled" in response.headers["location"]
    assert documents.latest_cover_letter(db, job_id, approved_only=False) is None
