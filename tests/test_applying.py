"""Application packets: reading forms from saved board responses, filling them from a made-up
applicant, and the review flow. No network, no model: boards and the model are stand-ins.

The fixtures under tests/fixtures/forms are real public form descriptions saved on 2026-12-14
(Ashby: Linear, OpenAI, Ramp; Greenhouse: Figma, Discord; Lever: Palantir, trimmed)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from job_hunter.applying import ashby, greenhouse, lever, packets
from job_hunter.applying.fill import (AnswerWriter, Filler, WrittenAnswer, choose_from_list, countries_in,
                                      fill_form, job_country)
from job_hunter.applying.forms import FormField, Option, posting_from_url
from job_hunter.applying.profile import Applicant, load_applicant
from job_hunter.config import Config, ResumeProfile
from job_hunter.db import Database
from job_hunter.models import JobPosting
from job_hunter.web import create_app

FORMS = Path(__file__).parent / "fixtures" / "forms"
RESUME_PATH = Path(__file__).parent / "fixtures" / "sample_resume.md"
RESUME = RESUME_PATH.read_text(encoding="utf-8")

LINEAR = ("linear", "d3bc1ced-3ce4-4086-a050-555055dbb1ff")
OPENAI = ("openai", "240d459b-696d-43eb-8497-fab3e56ecd9b")
RAMP = ("ramp", "34413f8d-26bf-4bbc-8ade-eb309a0e2245")


def load(name: str):
    text = (FORMS / name).read_text(encoding="utf-8")
    return text if name.endswith(".html") else json.loads(text)


def ashby_form(name: str, ids):
    return ashby.parse_form(load(name), *ids)


def applicant(**extra) -> Applicant:
    data = yaml.safe_load((Path(__file__).parents[1] / "applicant.example.yaml").read_text(encoding="utf-8"))
    data.update(extra)
    return Applicant.model_validate(data)


def job(location: str = "San Francisco, CA", company: str = "Linear", title: str = "Senior Fullstack Engineer"):
    return {"id": 1, "company": company, "title": title, "location": location, "url": "", "apply_url": "",
            "description": "We build issue tracking. You will own features end to end in TypeScript and SQL."}


def by_label(answers, start: str):
    return next(a for a in answers if a.field.label.startswith(start))


# ---- reading forms ------------------------------------------------------------------------


def test_ashby_form_fields_types_and_system_ids():
    form = ashby_form("ashby_linear_fullstack.json", LINEAR)
    assert form.ats == "ashby" and form.title == "Senior / Staff Fullstack Engineer"
    assert form.apply_url == f"https://jobs.ashbyhq.com/linear/{LINEAR[1]}/application"
    assert len(form.fields) == 14
    name = form.field("_systemfield_name")
    assert (name.label, name.kind, name.required, name.system) == ("Name", "text", True, "name")
    assert form.field("_systemfield_email").system == "email"
    assert form.field("_systemfield_resume").kind == "file"
    github = next(f for f in form.fields if f.label == "Github")  # non-breaking space removed
    assert github.required and "GitHub username" in github.description and github.section == "Links"
    assert next(f for f in form.fields if f.label.startswith("Are you based")).kind == "boolean"
    assert sum(f.kind == "long_text" for f in form.fields) == 4
    assert not any(f.voluntary for f in form.fields)


def test_ashby_selects_options_and_the_voluntary_survey():
    form = ashby_form("ashby_openai_research.json", OPENAI)
    auth = next(f for f in form.fields if f.label.startswith("Are you authorized"))
    assert auth.kind == "select" and [o.label for o in auth.options] == ["Other", "No", "Yes"]
    assert auth.options[2].value == "32770984004"
    heard = next(f for f in form.fields if f.label.startswith("How did you hear"))
    assert heard.kind == "multi_select" and len(heard.options) > 10
    veteran = next(f for f in form.fields if f.label == "Veteran Status")
    assert veteran.voluntary and veteran.kind == "select"
    assert form.field("phone").system == "phone" and form.field("cover_letter").system == "cover_letter"
    assert any("voluntary survey" in n for n in form.notes)


def test_ashby_location_and_phone_types():
    form = ashby_form("ashby_ramp_security.json", RAMP)
    location = form.field("_systemfield_location")
    assert location.kind == "location" and location.system == "location" and location.required
    assert any(f.kind == "phone" for f in form.fields)


def test_ashby_errors_are_reported():
    with pytest.raises(ashby.FormError):
        ashby.parse_form({"data": {"jobPosting": None}}, "x", "y")
    with pytest.raises(ashby.FormError):
        ashby.parse_form({"errors": [{"message": "bad"}]}, "x", "y")


def test_ashby_fetch_sends_only_a_read_query():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=load("ashby_linear_fullstack.json"))

    form = ashby.fetch_form(httpx.Client(transport=httpx.MockTransport(handler)), *LINEAR)
    assert len(form.fields) == 14 and len(seen) == 1
    body = json.loads(seen[0].content)
    assert seen[0].url.host == "jobs.ashbyhq.com" and body["query"].startswith("query ")
    assert "mutation" not in body["query"].lower() and "submit" not in body["query"].lower()


def test_greenhouse_form_with_eeo_compliance():
    form = greenhouse.parse_form(load("greenhouse_figma_ae.json"), "figma", "6280374004")
    assert form.ats == "greenhouse" and form.field("first_name").system == "first_name"
    resume = form.field("resume")
    assert resume.kind == "file" and resume.alt_keys == ["resume_text"]
    pronouns = next(f for f in form.fields if f.label == "Pronouns")
    assert pronouns.kind == "select" and pronouns.options
    auth = next(f for f in form.fields if f.label.startswith("Are you authorized"))
    assert auth.kind == "boolean" and [o.label for o in auth.options] == ["Yes", "No"]
    assert form.field("location").system == "location"
    assert not any(f.key in ("latitude", "longitude") for f in form.fields)
    veteran = form.field("veteran_status")
    assert veteran.voluntary


def test_greenhouse_demographic_questions_are_voluntary_even_when_required():
    form = greenhouse.parse_form(load("greenhouse_discord.json"), "discord", "8945798002")
    demographic = [f for f in form.fields if f.key.startswith("demographic_")]
    assert len(demographic) == 7 and all(f.voluntary for f in demographic)
    gender = next(f for f in demographic if f.label == "Gender")
    assert gender.required and any("wish to answer" in o.label for o in gender.options)


def test_lever_form_from_the_apply_page_html():
    form = lever.parse_form(load("lever_palantir_apply.html"), "palantir", "6ed76ce8-4156-4b60-b120-403538bd66cd")
    assert form.ats == "lever" and form.apply_url.endswith("/apply")
    assert form.field("name").system == "name" and form.field("name").required
    assert form.field("urls[LinkedIn]").system == "linkedin"
    assert form.field("resume").kind == "file"
    keys = [f.key for f in form.fields]
    assert "h-captcha-response" not in keys
    auth = next(f for f in form.fields if f.label.startswith("Are you legally authorized"))
    assert auth.kind == "boolean" and auth.required and auth.section == "Work Authorization"
    why = next(f for f in form.fields if f.label.startswith("Why do you want"))
    assert why.kind == "long_text" and not why.required
    languages = next(f for f in form.fields if f.label.startswith("Language"))
    assert languages.kind == "multi_select" and languages.options


def test_posting_urls():
    assert posting_from_url(f"https://jobs.ashbyhq.com/linear/{LINEAR[1]}/application") == ("ashby", *LINEAR)
    assert posting_from_url("https://job-boards.greenhouse.io/figma/jobs/6280374004") == ("greenhouse", "figma",
                                                                                       "6280374004")
    assert posting_from_url("https://boards.greenhouse.io/embed/job_app?for=acme&token=123") == ("greenhouse", "acme",
                                                                                              "123")
    assert posting_from_url("https://jobs.lever.co/palantir/6ed76ce8-4156-4b60-b120-403538bd66cd/apply")[0] == "lever"
    assert posting_from_url("https://example.com/careers/1") is None


# ---- the profile ------------------------------------------------------------------------------


def test_example_profile_loads_and_demographic_keys_are_refused(tmp_path):
    path = tmp_path / "applicant.yaml"
    path.write_text((Path(__file__).parents[1] / "applicant.example.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    me = load_applicant(path)
    assert me.first() == "Alex" and me.last() == "Example" and me.resume_file("anything").endswith(".pdf")
    path.write_text("name: A\ngender: x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="demographics"):
        load_applicant(path)
    path.write_text("name: A\ndemographics:\n  gender: Female\n", encoding="utf-8")
    assert load_applicant(path).demographics.gender == "Female"
    with pytest.raises(FileNotFoundError):
        load_applicant(tmp_path / "missing.yaml")


# ---- filling ---------------------------------------------------------------------------------------


def test_countries():
    assert countries_in("Are you authorized to work lawfully in the US?") == ["United States"]
    assert countries_in("Tell us about yourself") == []
    assert job_country("San Francisco, CA") == "United States"
    assert job_country("London, United Kingdom") == "United Kingdom"
    assert job_country("Remote") == ""


def test_linear_form_from_the_profile_and_rules():
    form = ashby_form("ashby_linear_fullstack.json", LINEAR)
    answers = fill_form(form.fields, Filler(applicant(), job()))
    assert by_label(answers, "Name").value == "Alex Example"
    assert by_label(answers, "Email").value == "alex.example@example.com"
    resume = by_label(answers, "Resume")
    assert resume.source == "profile" and resume.value.endswith("alex_example.pdf")
    assert by_label(answers, "Github").value == "alex-example-000"  # the form asks for the username
    assert by_label(answers, "LinkedIn").value.startswith("https://www.linkedin.com/")
    assert by_label(answers, "What country").value == "United States"
    notice = by_label(answers, "Notice")
    assert (notice.value, notice.source) == ("2 weeks", "rule")
    timezone = by_label(answers, "Are you based in a EU")
    assert timezone.is_blank() and timezone.needs_you  # not guessed from the country
    cover = by_label(answers, "Cover letter")
    assert cover.is_blank() and cover.needs_you and "cover letter" in cover.note.lower()
    referral = by_label(answers, "Has someone")
    assert referral.is_blank() and not referral.needs_you  # optional


def test_openai_form_selects_consents_and_survey():
    form = ashby_form("ashby_openai_research.json", OPENAI)
    answers = fill_form(form.fields, Filler(applicant(), job(company="OpenAI")))
    auth = by_label(answers, "Are you authorized")
    assert (auth.value, auth.source) == ("Yes", "rule")
    heard = by_label(answers, "How did you hear")
    assert heard.value == ["Other source (indicate in Additional Information)"]
    years = by_label(answers, "How many years")
    assert years.is_blank() and years.needs_you
    start = by_label(answers, "When can you start")
    assert start.value == "two weeks after an offer is accepted"
    hq = by_label(answers, "Are you able to work from our San Francisco")
    assert hq.value == "Yes" and "matched" in hq.note  # the user's own answers list
    for label in ("Applicant Arbitration", "I hereby certify"):
        consent = by_label(answers, label)
        assert consent.is_blank() and consent.needs_you and consent.reserved == "consent"
    veteran = by_label(answers, "Veteran Status")
    assert veteran.is_blank() and veteran.reserved == "voluntary"
    code = by_label(answers, "Where can we find samples of your code")
    assert code.value == "https://github.com/alex-example-000"


def test_authorization_for_a_country_not_in_the_profile_is_left_blank():
    field = FormField(key="q", label="Are you legally authorized to work in Germany?", kind="boolean", required=True)
    answer = Filler(applicant(), job()).fill(field)
    assert answer.is_blank() and "Germany" in answer.note
    sponsor = FormField(key="s", label="Will you require visa sponsorship?", kind="boolean", required=True)
    answer = Filler(applicant(), job(location="Toronto, Canada")).fill(sponsor)
    assert answer.value == "Yes"  # the profile says Canada needs sponsorship


def test_demographic_questions_are_never_answered_from_the_general_answers_list():
    form = greenhouse.parse_form(load("greenhouse_discord.json"), "discord", "8945798002")
    me = applicant(answers=[{"match": ["gender", "race", "veteran", "disability", "lgbt"], "answer": "Yes"}])
    answers = fill_form(form.fields, Filler(me, job(company="Discord")))
    for answer in answers:
        if answer.field.key.startswith("demographic_"):  # no `demographics` section in the profile
            assert answer.is_blank() and answer.reserved == "voluntary" and answer.needs_you
    assert by_label(answers, "First Name").value == "Alex"
    assert by_label(answers, "Are you legally authorized").value == "Yes"
    assert by_label(answers, "Are you currently located in the US").value == "Yes"
    figma = greenhouse.parse_form(load("greenhouse_figma_ae.json"), "figma", "6280374004")
    pronouns = by_label(fill_form(figma.fields, Filler(applicant(), job())), "Pronouns")
    assert pronouns.is_blank() and pronouns.reserved == "voluntary"


def test_an_answer_that_is_not_an_option_is_left_blank():
    field = FormField(key="q", label="How did you hear about us?", kind="select", required=True,
                      options=[Option(label="Referral", value="1"), Option(label="Conference", value="2")])
    answer = Filler(applicant(), job()).fill(field)
    assert answer.is_blank() and answer.needs_you
    assert choose_from_list(field, ["conference"]) == "Conference"


class FakeWriterBackend:
    def __init__(self, answer: WrittenAnswer):
        self.answer = answer
        self.prompts = []

    def ask(self, model, system, user, schema, temperature=0.0):
        self.prompts.append((system, user))
        return self.answer.model_copy()


def draft_one(written: WrittenAnswer, label: str = "Why do you want to work at Linear?"):
    backend = FakeWriterBackend(written)
    field = FormField(key="why", label=label, kind="long_text", required=True)
    filler = Filler(applicant(), job(), RESUME, "default", AnswerWriter(backend, "writer-model"))
    return filler.fill(field), backend


def test_a_grounded_drafted_answer_passes_the_checks():
    answer, backend = draft_one(WrittenAnswer(
        evidence=["Designed the experimentation framework used by 6 product teams"], answerable=True,
        answer="I designed the experimentation framework used by 6 product teams, and I want to bring that "
               "habit of measuring to features I own end to end."))
    assert answer.source == "model" and not answer.warnings and not answer.needs_you
    assert answer.evidence and "writer-model" in answer.note
    system, user = backend.prompts[0]
    assert "<resume>" in system and "Jordan Avery" in system and "<job_posting>" in user and "Linear" in user


def test_invented_evidence_and_numbers_are_flagged():
    answer, _ = draft_one(WrittenAnswer(
        evidence=["Led a team of 40 engineers at Google"], answerable=True,
        answer="I led 40 engineers and I am passionate about this."))
    text = " ".join(answer.warnings)
    assert answer.source == "model"
    assert "not found in your resume" in text and "The number 40" in text and "passionate" in text


def test_an_unanswerable_question_is_left_for_the_user():
    answer, _ = draft_one(WrittenAnswer(answerable=False, missing="your quota attainment figures"),
                          label="What is your % of quota attainment for each of the last 4 years?")
    assert answer.is_blank() and answer.needs_you and "quota attainment" in answer.note


def test_link_questions_are_not_sent_to_the_model():
    filler = Filler(applicant(), job(), RESUME, "default", AnswerWriter(FakeWriterBackend(WrittenAnswer(answerable=True)), "m"))
    field = FormField(key="p", label="Where can we find your publications, papers or research?", kind="text")
    assert not filler.wants_drafting(field)
    assert filler.wants_drafting(FormField(key="w", label="Why do you want to join Figma?", kind="long_text"))


# ---- packets: build, edit, approve ---------------------------------------------------------------------


@pytest.fixture
def setup(tmp_path):
    db_path = tmp_path / "data" / "jh.db"
    db = Database(db_path)
    job_id, _ = db.upsert_job(JobPosting(
        source="ashby", source_id=f"linear:{LINEAR[1]}", company="Linear", title="Senior / Staff Fullstack Engineer",
        location="Remote, US", url=f"https://jobs.ashbyhq.com/linear/{LINEAR[1]}", description="Build Linear."))
    config = Config(database=str(db_path), resumes=[ResumeProfile(name="eng", path=str(RESUME_PATH))])
    me = applicant(resume_files={"eng": str(tmp_path / "resume.pdf")})
    (tmp_path / "resume.pdf").write_bytes(b"%PDF-1.4 made up")
    return db, config, me, job_id


def build(setup, writer=None, **kwargs):
    db, config, me, job_id = setup
    form = ashby_form("ashby_linear_fullstack.json", LINEAR)
    return packets.build_packet(db, config, me, job_id, client=None, writer=writer, form=form, log=lambda _: None,
                                **kwargs)


def test_locating_the_posting_from_its_sighting(setup):
    db, _, _, job_id = setup
    assert packets.locate_posting(db, db.job(job_id)) == ("ashby", *LINEAR)


def test_build_writes_the_file_and_the_record(setup):
    db, config, _, job_id = setup
    app_id, packet = build(setup)
    row = db.application(app_id)
    assert row["status"] == "draft" and row["resume"] == "eng" and row["resume_file"].endswith("resume.pdf")
    assert row["apply_url"].endswith("/application")
    text = Path(row["file_path"]).read_text(encoding="utf-8")
    assert "NOTHING HERE IS SUBMITTED" in text and "LEFT FOR YOU" in text and "not read back" in text
    record = yaml.safe_load(text)
    assert record["fields"][0]["answer"] == "Alex Example" and record["resume_to_attach"].endswith("resume.pdf")
    assert packet.resume_profile == "eng"
    with pytest.raises(ValueError, match="already has"):
        build(setup)
    again, _ = build(setup, rebuild=True)
    assert again == app_id and len(db.applications()) == 1


def test_approval_needs_a_check_and_submission_is_recorded_by_hand(setup):
    db, _, _, _ = setup
    app_id, _ = build(setup)
    row = db.application(app_id)
    packet = packets.load_packet(row)
    cover = by_label(packet.answers, "Cover letter")
    timezone = by_label(packet.answers, "Are you based in a EU")
    packets.apply_edits(packet, {cover.field.key: "I would like to build tools for people who build software.",
                                 timezone.field.key: False})
    packets.save_packet(db, row, packet)
    with pytest.raises(packets.NeedsCheck) as caught:
        packets.approve(db, app_id)
    assert "Cover letter" not in caught.value.needs_you  # the edit counted
    packet = packets.approve(db, app_id, checked=True)
    assert db.application(app_id)["status"] == "approved"
    cover = by_label(packet.answers, "Cover letter")
    assert cover.source == "you" and cover.value.startswith("I would like")
    assert by_label(packet.answers, "Are you based in a EU").value == "No"
    with pytest.raises(ValueError):
        packets.approve(db, app_id, checked=True)
    with pytest.raises(ValueError):
        packets.save_packet(db, db.application(app_id), packet)  # approved answers are fixed
    packets.mark_submitted(db, app_id, "2026-12-10T12:00:00+00:00")
    row = db.application(app_id)
    assert row["status"] == "submitted" and row["submitted_at"] == "2026-12-10T12:00:00+00:00"
    assert db.application_counts()["submitted"] == 1
    assert "submitted by hand" in Path(row["file_path"]).read_text(encoding="utf-8")


def test_the_user_can_answer_sensitive_fields_and_bad_options_are_refused():
    form = ashby_form("ashby_openai_research.json", OPENAI)
    answers = fill_form(form.fields, Filler(applicant(), job(company="OpenAI")))
    packet = packets.Packet(job_id=1, company="OpenAI", job_title="RE", ats="ashby", answers=answers)
    veteran = by_label(answers, "Veteran Status")
    packets.apply_edits(packet, {veteran.field.key: "I am not a protected veteran"})
    assert veteran.value == "I am not a protected veteran" and veteran.source == "you"
    auth = by_label(answers, "Are you authorized")
    with pytest.raises(ValueError, match="not one of the options"):
        packets.apply_edits(packet, {auth.field.key: "Maybe"})
    packets.apply_edits(packet, {auth.field.key: "no"})
    assert auth.value == "No" and auth.source == "you"


MY_DEMOGRAPHICS = {"gender": "Male", "race": "White", "ethnicity": "Irish, European descent", "disability": "No"}


def test_demographics_come_only_from_the_users_own_section():
    me = applicant(demographics=MY_DEMOGRAPHICS)
    discord = greenhouse.parse_form(load("greenhouse_discord.json"), "discord", "8945798002")
    answers = fill_form(discord.fields, Filler(me, job(company="Discord")))
    assert by_label(answers, "Gender").value == "Male"
    assert by_label(answers, "Gender Identity").value == "Man"
    assert by_label(answers, "Race and Ethnicity").value.startswith("White")
    assert by_label(answers, "Race or Ethnicity (optional)").value == ["White or European"]
    assert by_label(answers, "Disability Status").value.startswith("No, I do not have a disability")
    for label in ("Veteran Status", "I consider myself a member of the LGBTQ+"):  # not given: left blank
        left = by_label(answers, label)
        assert left.is_blank() and left.needs_you, label
    given = by_label(answers, "Gender")
    assert given.source == "profile" and given.reserved == "voluntary" and "demographics" in given.note
    figma = greenhouse.parse_form(load("greenhouse_figma_ae.json"), "figma", "6280374004")
    pronouns = by_label(fill_form(figma.fields, Filler(me, job())), "Pronouns")
    assert pronouns.is_blank()  # pronouns were not given, and are not inferred from gender


def test_consents_are_ticked_only_when_the_user_agrees_to_all():
    form = ashby_form("ashby_openai_research.json", OPENAI)
    agreed = fill_form(form.fields, Filler(applicant(consents={"agree_to_all": True}), job(company="OpenAI")))
    arbitration = by_label(agreed, "Applicant Arbitration")
    assert arbitration.value and arbitration.value[0].startswith("I acknowledge")
    assert arbitration.warnings and not arbitration.needs_you
    notetaker = FormField(key="n", label="May we use AI notetakers in interviews?", kind="select", required=True,
                          options=[Option(label="No, I do not consent", value="0"),
                                   Option(label="Yes, I consent", value="1")])
    assert Filler(applicant(consents={"agree_to_all": True}), job()).fill(notetaker).value == "Yes, I consent"
    assert Filler(applicant(), job()).fill(notetaker).is_blank()


def test_cover_letters_come_only_from_the_attachment_seam():
    from job_hunter.applying.attachments import Attachment

    field = FormField(key="c", label="Cover letter", kind="long_text", required=True,
                      description="Tell us why you want to join our team!")
    backend = FakeWriterBackend(WrittenAnswer(answerable=True, answer="x", evidence=[]))
    filler = Filler(applicant(), job(), RESUME, "default", AnswerWriter(backend, "m"))
    assert filler.fill(field).is_blank() and not backend.prompts  # the model never writes one
    letter = Attachment(path="letters/acme.pdf", text="Dear team, ...", note="approved in documents")
    with_letter = Filler(applicant(), job(), RESUME, "default", cover_letter=letter)
    assert with_letter.fill(field).value == "Dear team, ..."
    upload = FormField(key="cover_letter", label="Cover Letter", kind="file", system="cover_letter")
    assert with_letter.fill(upload).value == "letters/acme.pdf"


def test_resume_file_seam_falls_back_to_the_chosen_resume(setup, tmp_path):
    from job_hunter.applying.attachments import resume_file_for_job

    db, config, me, job_id = setup
    profile = config.pick_resume("Senior / Staff Fullstack Engineer")
    assert resume_file_for_job(config, me, db.job(job_id), profile).path.endswith("resume.pdf")
    # Nothing listed in applicant.yaml and no PDF of your own: the Markdown is made into a PDF.
    made = resume_file_for_job(config, applicant(resume_files={}), db.job(job_id), profile)
    assert made.path.endswith("Alex Example - Resume.pdf") and Path(made.path).read_bytes().startswith(b"%PDF")
    assert "data" in Path(made.path).parts and "made into a PDF" in made.note and made.warning
    # A PDF you made next to the resume's Markdown is used as it is.
    md = tmp_path / "eng.md"
    md.write_text(RESUME, encoding="utf-8")
    (tmp_path / "eng.pdf").write_bytes(b"%PDF-1.4 my own")
    own = resume_file_for_job(config, applicant(resume_files={}), db.job(job_id), ResumeProfile(name="eng", path=str(md)))
    assert own.path == str(tmp_path / "eng.pdf") and not own.warning
    # No text to make one from: the text path, with a warning.
    gone = ResumeProfile(name="eng", path=str(tmp_path / "missing.md"))
    bare = resume_file_for_job(config, applicant(resume_files={}), db.job(job_id), gone)
    assert bare.path == str(tmp_path / "missing.md") and "PDF" in bare.warning


def test_cover_letter_seam_uses_only_an_approved_letter(setup):
    from job_hunter import documents
    from job_hunter.applying.attachments import cover_letter_for_job

    db, config, me, job_id = setup
    job_row = db.job(job_id)
    assert cover_letter_for_job(config, job_row, db, me) is None  # no letter at all
    letter = "# Alex Example\n\n10 December 2026\n\nDear Linear Hiring Team,\n\nI build tools.\n\nSincerely,\n\nAlex Example\n"
    doc_id = documents.create(db, "cover_letter", "Linear letter", letter, job_id=job_id)
    pending = cover_letter_for_job(config, job_row, db, me)
    assert not pending.path and not pending.text and "not approved" in pending.warning
    upload = FormField(key="cover_letter", label="Cover Letter", kind="file", system="cover_letter", required=True)
    left = Filler(me, job_row, RESUME, "eng", cover_letter=pending).fill(upload)
    assert left.is_blank() and left.needs_you and "not approved" in left.note
    documents.approve(db, doc_id)
    ready = cover_letter_for_job(config, job_row, db, me)
    assert ready.path.endswith("Alex Example - Cover letter.pdf") and Path(ready.path).read_bytes().startswith(b"%PDF")
    assert ready.text.startswith("Dear Linear Hiring Team,") and "# Alex" not in ready.text
    _, packet = build(setup)
    cover = by_label(packet.answers, "Cover letter")
    assert cover.value and cover.source == "profile" and "Linear letter" in cover.note


def test_the_state_you_live_in_comes_from_your_profile():
    states = [Option(label=s, value=s) for s in ("Arizona", "California", "Colorado")]
    field = FormField(key="q", label="Please select the state in which you currently reside", kind="select",
                      required=True, options=states)
    me = applicant(location={"city": "Los Angeles", "region": "California", "country": "United States"})
    answer = Filler(me, job()).fill(field)
    assert answer.value == "California" and answer.source == "rule"
    elsewhere = applicant(location={"city": "Austin", "region": "Texas", "country": "United States"})
    assert Filler(elsewhere, job()).fill(field).is_blank()  # not an option: left for you


def test_dashboard_opens_the_filled_form_but_never_for_a_finished_packet(setup):
    db, _, _, _ = setup
    app_id, _ = build(setup)
    opened = []
    client = TestClient(create_app(db.path, raw_config={}, env={}, fill_launcher=opened.append))
    assert "Open and fill the real form" in client.get(f"/applications/{app_id}").text
    response = client.post(f"/applications/{app_id}/fill", follow_redirects=False)
    assert response.status_code == 303 and "msg=" in response.headers["location"] and opened == [app_id]
    assert client.get(f"/applications/{app_id}/fill").status_code == 405  # never on a plain link
    packets.approve(db, app_id, checked=True)
    packets.mark_submitted(db, app_id, "2026-12-10T12:00:00+00:00")
    again = client.post(f"/applications/{app_id}/fill", follow_redirects=False)
    assert "err=" in again.headers["location"] and opened == [app_id]


def test_dashboard_review_page_edit_and_approve(setup):
    db, _, _, _ = setup
    app_id, packet = build(setup)
    client = TestClient(create_app(db.path, raw_config={}, env={}))
    listing = client.get("/applications")
    assert listing.status_code == 200 and "Senior / Staff Fullstack Engineer" in listing.text
    page = client.get(f"/applications/{app_id}")
    assert page.status_code == 200
    assert f"https://jobs.ashbyhq.com/linear/{LINEAR[1]}/application" in page.text
    assert "Nothing here is submitted" in page.text and f'href="/jobs/{packet.job_id}"' in page.text
    job_page = client.get(f"/jobs/{packet.job_id}").text
    assert f'href="/applications/{app_id}"' in job_page and "needs review" in job_page
    index = next(i for i, a in enumerate(packet.answers) if a.field.label == "Cover letter")
    form = {"action": "save", f"f{index}": "Short cover note.", "resume_file": packet.resume_file}
    saved = client.post(f"/applications/{app_id}/decide", data=form, follow_redirects=False)
    assert saved.status_code == 303 and "Saved" in saved.headers["location"]
    stored = packets.load_packet(db.application(app_id))
    assert by_label(stored.answers, "Cover letter").value == "Short cover note."
    assert "Short cover note." in Path(db.application(app_id)["file_path"]).read_text(encoding="utf-8")
    assert "Needs review" in client.get("/applications").text
    refused = client.post(f"/applications/{app_id}/decide", data={"action": "approve"}, follow_redirects=False)
    assert "err=" in refused.headers["location"] and db.application(app_id)["status"] == "draft"
    approved = client.post(f"/applications/{app_id}/decide", data={"action": "approve", "checked": "1"},
                           follow_redirects=False)
    assert "msg=" in approved.headers["location"] and db.application(app_id)["status"] == "approved"
    assert "ready to submit" in client.get(f"/applications/{app_id}").text
    done = client.post(f"/applications/{app_id}/submitted", data={"submitted_on": "2026-12-11"}, follow_redirects=False)
    assert "msg=" in done.headers["location"]
    row = db.application(app_id)
    assert row["status"] == "submitted" and row["submitted_at"].startswith("2026-12-1")
    assert "Applications submitted" in client.get("/").text
    assert client.get("/applications/999").status_code == 404


def test_no_code_in_the_applying_package_can_submit():
    """A guard on the hard rule: the package only reads forms. It never names a submit endpoint or a
    GraphQL mutation, and its only POST is Ashby's read query."""
    source = "\n".join(p.read_text(encoding="utf-8") for p in (Path(packets.__file__).parent).glob("*.py"))
    lowered = source.lower()
    assert "mutation" not in lowered
    assert "applicationformsubmit" not in lowered and "/applications/new" not in lowered
    assert source.count('"POST"') == 1 and 'request(client, "ashby", "POST"' in source
