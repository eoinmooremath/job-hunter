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
        Answer(field=FormField(key="gender", label="Gender", kind="select", voluntary=True,
                               options=[Option(label="Male", value="1"), Option(label="Female", value="2")]),
               value="", source="blank", needs_you=True, reserved="voluntary", note="Voluntary question."),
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


def panel_text(page) -> str:
    """The panel's text: it is drawn inside a shadow root, which the page's own text does not include."""
    return page.evaluate("document.getElementById('job-hunter-panel').shadowRoot.getElementById('job-hunter-panel').innerText")


def _launch():
    sync_api = pytest.importorskip("playwright.sync_api")
    pw = sync_api.sync_playwright().start()
    for channel in ("chrome", "msedge"):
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
        panel = panel_text(page)
        assert "Nothing has been submitted" in panel and "Alex Example - Resume.pdf" in panel
        assert "What is your salary expectation?" in panel and "packet #7" in panel
        assert "left for you" in panel.lower() and "filled in for you" in panel.lower()
        assert page.evaluate("window.submitted || window.clickedSubmit || false") is False
    finally:
        chromium.close()
        pw.stop()


def test_the_panel_shows_at_once_and_follows_the_filling(tmp_path):
    pw, chromium = _launch()
    try:
        page = chromium.new_page()
        page.goto(FORM.as_uri())
        p = packet(tmp_path)
        steps = browser.plan(p)
        browser.show_panel(page, 3, p, steps, state="loading")
        assert "Opening the form" in panel_text(page)
        seen = []
        browser.fill_page(page, steps, progress=lambda n: (browser.show_panel(page, 3, p, steps, state="filling", done=n),
                                                           seen.append(page.inner_text("#job-hunter-panel .status"))))
        assert seen[0].startswith("Filling in the form… 1 of 9") and seen[-1].endswith("9 of 9 fields")
        browser.show_panel(page, 3, p, steps)
        assert page.evaluate("document.querySelectorAll('#job-hunter-panel').length") == 1  # redrawn, not stacked
        assert "1 file attached" in page.inner_text("#job-hunter-panel .chips")
    finally:
        chromium.close()
        pw.stop()


def test_remember_saves_what_you_entered_on_the_form(tmp_path):
    applicant = tmp_path / "applicant.yaml"
    applicant.write_text("name: Alex Example\nanswers: []\ndemographics:\n  gender: \"\"\n", encoding="utf-8")
    pw, chromium = _launch()
    try:
        context = chromium.new_context()
        p = packet(tmp_path)
        context.expose_binding("jhRemember", lambda source, items: browser._remember(p, applicant, items))
        page = context.new_page()
        page.goto(FORM.as_uri())
        steps = browser.fill_page(page, browser.plan(p))
        browser.show_panel(page, 3, p, steps, can_remember=True)
        page.select_option("#gender", label="Female")
        page.fill("#q_salary", "Open to discuss")
        page.fill("#first_name", "Alexander")  # a filled field you change
        page.fill("#why", "Because of the agents.")  # a long written answer: not kept unless ticked
        page.wait_for_function("document.getElementById('job-hunter-panel').shadowRoot.getElementById('job-hunter-panel').innerText.includes('Your answer: Female')")
        page.wait_for_function("document.getElementById('job-hunter-panel').shadowRoot.getElementById('job-hunter-panel').innerText.includes('You changed it to: Alexander')")
        page.locator("#job-hunter-panel .remember").click()
        page.wait_for_function("document.getElementById('job-hunter-panel').shadowRoot.querySelector('.saved').innerText.includes('Saved')")
        from job_hunter.applying.profile import load_applicant
        me = load_applicant(applicant)
        assert me.demographics.gender == "Female"
        kept = {a.match[0]: a for a in me.answers}
        assert kept["What is your salary expectation?"].answer == "Open to discuss"
        assert kept["First Name"].answer == "Alexander" and kept["First Name"].exact
        assert "Why Acme?" not in kept and "Email" not in kept  # unticked, and unchanged
        assert kept["First Name"].matches("First name") and not kept["First Name"].matches("Preferred First Name")
        assert page.evaluate("window.submitted || window.clickedSubmit || false") is False
    finally:
        chromium.close()
        pw.stop()


TWO_PART_RACE = """<form>
  <label for="hispanic_ethnicity">Are you Hispanic/Latino?</label>
  <select id="hispanic_ethnicity" onchange="show(this.value)"><option value="">Select...</option>
    <option>Yes</option><option>No</option><option>Decline To Self Identify</option></select>
  <div id="box"></div>
</form>
<script>function show(v) { document.getElementById('box').innerHTML = v !== 'No' ? '' :
  '<label for="race">Race</label><select id="race"><option value="">Select...</option><option>White</option>' +
  '<option>Asian</option><option>Decline To Self Identify</option></select>'; }</script>"""


@pytest.mark.parametrize("answer, hispanic, race", [("Asian", "No", "Asian"),
                                                    ("Decline To Self Identify", "Decline To Self Identify", None),
                                                    ("Hispanic or Latino", "Yes", None)])
def test_a_race_question_asked_in_two_parts(answer, hispanic, race):
    pw, chromium = _launch()
    try:
        page = chromium.new_page()
        page.set_content(TWO_PART_RACE)
        step = browser.Step(label="Race", key="race", kind="select", value=answer, action="choose")
        browser.fill_page(page, [step])
        assert step.result == "filled" and "Hispanic/Latino" in step.detail
        assert page.eval_on_selector("#hispanic_ethnicity", "e => e.selectedOptions[0].text") == hispanic
        if race:
            assert page.eval_on_selector("#race", "e => e.selectedOptions[0].text") == race
        else:
            assert page.locator("#race").count() == 0
    finally:
        chromium.close()
        pw.stop()


def test_saving_automatically(tmp_path):
    applicant = tmp_path / "applicant.yaml"
    applicant.write_text("name: Alex Example\nanswers: []\ndemographics:\n  gender: \"\"\n", encoding="utf-8")
    pw, chromium = _launch()
    try:
        page = chromium.new_page()
        p = packet(tmp_path)
        page.expose_binding("jhRemember", lambda source, items: browser._remember(p, applicant, items))
        page.goto(FORM.as_uri())
        steps = browser.fill_page(page, browser.plan(p))
        browser.show_panel(page, 3, p, steps, can_remember=True, auto_save=True)
        page.select_option("#gender", label="Male")
        page.wait_for_function("document.getElementById('job-hunter-panel').shadowRoot.querySelector('.saved').innerText.includes('Saved automatically')",
                               timeout=8000)
        from job_hunter.applying.profile import load_applicant
        assert load_applicant(applicant).demographics.gender == "Male"
    finally:
        chromium.close()
        pw.stop()


def test_the_open_button_shows_the_file_in_a_new_tab(tmp_path):
    pw, chromium = _launch()
    try:
        context = chromium.new_context()
        page = context.new_page()
        p = packet(tmp_path)
        steps = browser.plan(p)
        page.expose_binding("jhOpenFile", lambda source, index: browser.open_file(page, steps, index))
        page.goto(FORM.as_uri())
        browser.fill_page(page, steps)
        browser.show_panel(page, 3, p, steps, can_open=True)
        resume = next(i for i, s in enumerate(steps) if s.label == "Resume/CV")
        # A hidden browser downloads a PDF rather than showing it; a text file shows the same path.
        text = tmp_path / "Alex Example - Resume.txt"
        text.write_text("resume", encoding="utf-8")
        steps[resume].value = str(text)
        assert page.locator("#job-hunter-panel .jh-open").count() == 1  # the cover letter has no file
        with context.expect_page() as opened:
            page.locator(f'#job-hunter-panel .jh-open[data-i="{resume}"]').click()
        opened.value.wait_for_url("**/*Resume.txt")
        assert browser.open_file(page, steps, 0) is False  # not a file field
        assert browser.open_file(page, steps, "../../etc") is False
    finally:
        chromium.close()
        pw.stop()


def test_the_page_styles_cannot_reach_the_panel(tmp_path):
    pw, chromium = _launch()
    try:
        page = chromium.new_page()
        page.set_content("<style>* { line-height: 0 !important; font-size: 40px !important; }"
                         " div, li, span { position: absolute !important; }</style><form><input id='x'></form>")
        p = packet(tmp_path)
        browser.show_panel(page, 3, p, browser.fill_page(page, browser.plan(p)))
        style = page.evaluate("""() => { const n = document.getElementById('job-hunter-panel').shadowRoot
            .querySelector('.note'); const s = getComputedStyle(n);
            return {line: s.lineHeight, size: s.fontSize, position: s.position}; }""")
        assert style == {"line": style["line"], "size": "13px", "position": "static"} and style["line"] != "0px"
    finally:
        chromium.close()
        pw.stop()


def test_panel_settings_are_kept(tmp_path):
    settings = browser.BrowserSettings.load(tmp_path)
    assert settings.auto_save is False
    settings.set_auto_save(True)
    assert browser.BrowserSettings.load(tmp_path).auto_save is True
    assert browser.BrowserSettings.load(None).auto_save is False


def test_later_fills_open_as_tabs_of_one_window(tmp_path):
    sync_api = pytest.importorskip("playwright.sync_api")
    choice = browser.BrowserChoice(name="Google Chrome", channel="chrome")
    if not browser.browser_executable(choice):
        pytest.skip("no installed Chrome")
    port = 9391
    with sync_api.sync_playwright() as pw:
        first = browser.shared_window(pw, choice, tmp_path, port=port, extra_args=("--headless=new",))
        assert first is not None and first[1] is True  # this call started it
        tab_one = browser.new_tab(*first)
        second = browser.shared_window(pw, choice, tmp_path, port=port)
        assert second is not None and second[1] is False  # the next one joins it
        tab_two = browser.new_tab(*second)
        try:
            assert tab_one is not tab_two
            assert len(second[0].contexts[0].pages) >= 2
        finally:
            # A connected browser only disconnects on close(); ask Chrome itself to quit.
            try:
                second[0].new_browser_cdp_session().send("Browser.close")
            except Exception:
                pass


ASHBY_LIKE = """<form onsubmit="window.submitted = true; event.preventDefault();">
  <div data-field-path="auth"><label for="auth">Are you legally authorized to work in the United States?</label>
    <div><button aria-pressed="false" onclick="press(this)">Yes</button><button aria-pressed="false" onclick="press(this)">No</button>
      <input type="checkbox" tabindex="-1" name="auth" style="display:none"></div></div>
  <div data-field-path="_systemfield_location"><label>Current Location</label>
    <input role="combobox" placeholder="Start typing..." oninput="suggest(this.value)"><ul id="list" role="listbox"></ul></div>
  <button type="submit" onclick="window.clickedSubmit = true">Submit Application</button>
</form>
<script>
function press(b) { for (const o of b.parentElement.querySelectorAll('button')) o.setAttribute('aria-pressed', String(o === b)); }
function suggest(v) { const list = document.getElementById('list'); list.innerHTML = '';
  if (v.startsWith('San Fr')) for (const t of ['San Francisco, California, United States', 'San Francisco, Cordoba, Argentina']) {
    const li = document.createElement('li'); li.setAttribute('role', 'option'); li.textContent = t;
    li.onclick = () => { document.querySelector('[role=combobox]').value = t; list.innerHTML = ''; }; list.appendChild(li); } }
</script>"""


def test_ashby_yes_no_buttons_and_location_box():
    pw, chromium = _launch()
    try:
        page = chromium.new_page()
        page.set_content(ASHBY_LIKE)
        steps = [browser.Step(label="Are you legally authorized to work in the United States?", key="auth",
                              kind="boolean", value="Yes", action="choose"),
                 browser.Step(label="Current Location", key="_systemfield_location", kind="location",
                              value="San Francisco, California, United States", action="choose")]
        browser.fill_page(page, steps)
        assert [s.result for s in steps] == ["filled", "filled"], [s.detail for s in steps]
        assert page.get_attribute("button:text-is('Yes')", "aria-pressed") == "true"
        assert page.input_value("[role=combobox]") == "San Francisco, California, United States"
        assert page.evaluate("window.submitted || window.clickedSubmit || false") is False  # a Yes press never submits
    finally:
        chromium.close()
        pw.stop()


def test_browser_choice():
    assert browser.resolve_browser("msedge").channel == "msedge"
    assert browser.resolve_browser(r"C:\Apps\brave.exe").executable == r"C:\Apps\brave.exe"
    choice = browser.resolve_browser("default")
    assert choice.channel or choice.executable
