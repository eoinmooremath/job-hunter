"""Filling the real form in a browser: every answer placed, files attached, a panel saying what was
filled, and nothing submitted. Runs a local form in headless Edge or Chrome; skipped when neither
(or Playwright) is available."""

import ast
from pathlib import Path

import pytest

from job_hunter.applying import browser
from job_hunter.applying.fill import Answer
from job_hunter.applying.forms import FormField, Option
from job_hunter.applying.packets import Packet

FORM = Path(__file__).parent / "fixtures" / "forms" / "local_form.html"


def packet(tmp_path) -> Packet:
    resume = tmp_path / "Alex Example - Resume.pdf"
    resume.write_bytes(b"%PDF-1.4 made up")
    yes_no = [Option(label="Yes", value="1"), Option(label="No", value="0")]
    return Packet(job_id=1, company="Acme", job_title="Agent Engineer", ats="greenhouse",
                  apply_url=FORM.as_uri(), resume_file=str(resume), answers=[
        Answer(field=FormField(key="first_name", label="First Name", kind="text", required=True), value="Alex", source="profile"),
        Answer(field=FormField(key="email", label="Email", kind="email", required=True), value="alex@example.com", source="profile"),
        Answer(field=FormField(key="resume", label="Resume/CV", kind="file", required=True, system="resume"),
               value=str(resume), source="profile"),
        Answer(field=FormField(key="cover_letter", label="Cover Letter", kind="file"), value="", source="blank",
               note="No approved cover letter."),
        Answer(field=FormField(key="question_1", label="Are you legally authorized to work in the United States?",
                               kind="boolean", required=True, options=yes_no), value="Yes", source="rule"),
        Answer(field=FormField(key="question_2", label="What is your salary expectation?", kind="text", required=True),
               value="", source="blank", needs_you=True, note="Salary questions are left for you."),
        Answer(field=FormField(key="pronouns", label="Pronouns", kind="multi_select",
                               options=[Option(label="He/him", value="he"), Option(label="They/them", value="they")]),
               value=["They/them"], source="you"),
        Answer(field=FormField(key="question_3", label="Why Acme?", kind="long_text"), value="I build agents.",
               source="model"),
    ])


def test_the_plan_needs_no_browser(tmp_path):
    steps = {s.label: s for s in browser.plan(packet(tmp_path))}
    assert steps["First Name"].action == "type" and steps["Resume/CV"].action == "upload"
    assert steps["Cover Letter"].action == "leave" and steps["What is your salary expectation?"].action == "leave"
    assert steps["Are you legally authorized to work in the United States?"].action == "choose"
    assert steps["Pronouns"].action == "tick" and steps["Why Acme?"].source == "drafted"


def test_nothing_in_the_module_can_submit():
    source = Path(browser.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
    assert not [c for c in calls if c.func.attr in ("press", "submit", "dispatch_event", "request", "post")]
    strings = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    code_strings = [s for s in strings if s is not ast.get_docstring(tree)]
    assert not [s for s in code_strings if s.strip() in ("Enter", "NumpadEnter")]
    assert not [s for s in code_strings if "requestSubmit" in s or ".submit(" in s or ".click()" in s and "submit" in s.lower()]


def _launch():
    sync_api = pytest.importorskip("playwright.sync_api")
    pw = sync_api.sync_playwright().start()
    for channel in ("msedge", "chrome"):
        try:
            return pw, pw.chromium.launch(channel=channel, headless=True)
        except Exception:
            continue
    pw.stop()
    pytest.skip("no installed Edge or Chrome for Playwright")


class PlacingModel:
    """Stands in for the local model: points each unplaced answer at a control by its label."""

    def __init__(self, wanted: dict[str, str]):
        self.wanted, self.calls = wanted, []

    def ask(self, model, system, user, schema, temperature=0.0):
        self.calls.append(user)
        answers = [line for line in user.split("<answers>\n")[1].split("\n</answers>")[0].splitlines()]
        controls = user.split("<controls>\n")[1].split("\n</controls>")[0].splitlines()
        placed = []
        for line in answers:
            number, label = line.split(". ", 1)[0], line.split(". ", 1)[1].split(" | ")[0]
            target = self.wanted.get(label)
            control = next((int(c.split(". ", 1)[0]) for c in controls if target and target in c), None)
            placed.append({"answer": int(number), "control": control, "reason": f"label {target}"})
        return schema.model_validate({"placed": placed})


def test_the_local_model_places_fields_the_rules_could_not_find(tmp_path):
    pw, chromium = _launch()
    try:
        page = chromium.new_page()
        page.goto(FORM.as_uri())
        p = packet(tmp_path)
        p.answers.append(Answer(field=FormField(key="preferred_name", label="Preferred First Name", kind="text"),
                                value="Al", source="profile"))
        p.answers.append(Answer(field=FormField(key="cv_upload", label="Upload your CV", kind="file"),
                                value=p.resume_file, source="profile"))
        steps = browser.fill_page(page, browser.plan(p))
        by = {s.label: s for s in steps}
        assert by["Preferred First Name"].result == "not found" and by["Upload your CV"].result == "not found"
        model = PlacingModel({"Preferred First Name": "What should we call you?", "Upload your CV": "Your portfolio"})
        browser.model_place(page, steps, model, "local-model")
        assert len(model.calls) == 1 and "Preferred First Name" in model.calls[0]
        assert by["Preferred First Name"].result == "filled" and "local model" in by["Preferred First Name"].detail
        assert page.input_value("#pref") == "Al"
        assert by["Upload your CV"].result == "not found"  # a file into a text box is refused
        assert page.input_value("#site") == ""
        assert page.evaluate("window.submitted || window.clickedSubmit || false") is False
    finally:
        chromium.close()
        pw.stop()


def test_fills_the_form_attaches_files_shows_the_panel_and_submits_nothing(tmp_path):
    pw, chromium = _launch()
    try:
        page = chromium.new_page()
        page.goto(FORM.as_uri())
        p = packet(tmp_path)
        steps = browser.fill_page(page, browser.plan(p))
        browser.show_panel(page, 7, p, steps)
        results = {s.label: s.result for s in steps}
        assert results["First Name"] == results["Resume/CV"] == "filled"
        assert results["Are you legally authorized to work in the United States?"] == "filled"
        assert results["Pronouns"] == results["Why Acme?"] == "filled"
        assert results["Cover Letter"] == results["What is your salary expectation?"] == "left for you"
        assert page.input_value("#first_name") == "Alex" and page.input_value("#q_auth") == "1"
        assert page.input_value("#why") == "I build agents."
        assert page.evaluate("document.getElementById('resume').files.length") == 1
        assert page.is_checked("input[value='they']") and not page.is_checked("input[value='he']")
        panel = page.inner_text("#job-hunter-panel")
        assert "Nothing has been submitted" in panel and "Alex Example - Resume.pdf" in panel
        assert "What is your salary expectation?" in panel and "packet #7" in panel
        assert page.evaluate("window.submitted || window.clickedSubmit || false") is False
    finally:
        chromium.close()
        pw.stop()
