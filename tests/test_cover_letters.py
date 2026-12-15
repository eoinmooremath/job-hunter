import re
from datetime import date
from pathlib import Path

import pytest

from job_hunter.config import SenderSettings
from job_hunter.cover_letters import CoverLetter, CoverLetterDraft, format_date, write_cover_letter
from job_hunter.llm import LLMError
from job_hunter.models import JobAnalysis, Match

RESUME = (Path(__file__).parent / "fixtures" / "sample_resume.md").read_text(encoding="utf-8")
TODAY = date(2026, 12, 5)

JOB = {"company": "Ramp", "title": "Data Scientist", "location": "New York, NY", "team": ""}
ANALYSIS = {
    "summary": "Analytics role on the growth team.",
    "must_haves": ["Strong SQL", "Minimum of 4 years in analytics"],
    "nice_to_haves": ["dbt"],
    "responsibilities": ["Drive experimentation"],
    "team": "Growth Data",
}
SENDER = SenderSettings(name="Jordan Avery", email="jordan@example.com", phone="555 0100",
                        linkedin_url="https://linkedin.com/in/jordan-example", calendar_url="https://cal.example/j")


def good_letter(**overrides) -> CoverLetterDraft:
    base = dict(
        matches=[
            Match(need="Strong SQL", resume_quote="Wrote the SQL pipelines in BigQuery"),
            Match(need="Experimentation", resume_quote="ran over 120 A/B tests"),
        ],
        opening="I am applying for the Data Scientist role on Ramp's Growth Data team, because the role centres "
                "on experimentation, which is most of my current work.",
        body=[
            "The posting asks for someone to drive experimentation. At Northwind Payments I designed the "
            "framework 6 product teams use and ran over 120 A/B tests.",
            "You also need strong SQL. I wrote the SQL pipelines in BigQuery that replaced a weekly manual "
            "reporting process, and I own the dbt and Snowflake models behind our revenue dashboards.",
        ],
        closing="I would bring a working experimentation practice to the team and would welcome a conversation.",
    )
    return CoverLetterDraft(**{**base, **overrides})


class StubBackend:
    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.calls = answer or good_letter(), error, []

    def ask(self, model, system, user, schema, temperature=0.0):
        self.calls.append({"model": model, "system": system, "user": user, "schema": schema, "temperature": temperature})
        if self.error:
            raise self.error
        return self.answer


def write(answer=None, analysis=ANALYSIS, **kwargs) -> tuple[CoverLetter, StubBackend]:
    backend = StubBackend(answer)
    kwargs.setdefault("today", TODAY)
    letter = write_cover_letter(backend, "draft-model", JOB, analysis, RESUME, SENDER, **kwargs)
    return letter, backend


# ---- layout the code adds ----------------------------------------------------------


def test_the_letter_is_laid_out_by_code():
    letter, _ = write(contact_name="Drew Kim")
    blocks = letter.markdown.rstrip("\n").split("\n\n")
    assert blocks[0] == ("# Jordan Avery\n"
                         "jordan@example.com · 555 0100 · https://linkedin.com/in/jordan-example")
    assert blocks[1] == "5 December 2026"
    assert blocks[2] == "Dear Drew,"
    assert blocks[3].startswith("I am applying for the Data Scientist role")
    assert blocks[4].startswith("The posting asks for someone") and blocks[5].startswith("You also need")
    assert blocks[6].startswith("I would bring")
    assert blocks[7] == "Sincerely,\nJordan Avery"
    assert len(blocks) == 8


def test_without_a_contact_it_is_addressed_to_the_hiring_team_and_only_filled_details_show():
    sender = SenderSettings(name="Jordan Avery", linkedin_url="https://linkedin.com/in/jordan-example")
    letter = write_cover_letter(StubBackend(), "m", JOB, ANALYSIS, RESUME, sender, today=TODAY)
    blocks = letter.markdown.split("\n\n")
    assert blocks[0] == "# Jordan Avery\nhttps://linkedin.com/in/jordan-example"
    assert blocks[2] == "Dear Hiring Team,"


def test_dates_have_no_leading_zero():
    assert format_date(date(2026, 12, 15)) == "15 December 2026"
    assert format_date(date(2027, 1, 3)) == "3 January 2027"


def test_greetings_sign_offs_quotes_and_angle_brackets_from_the_model_are_removed():
    answer = good_letter(
        opening='"Dear Drew, I am applying for\nthe Data Scientist role."',
        closing="I would welcome a conversation. Sincerely, Jordan Avery",
        body=["I wrote the SQL pipelines in BigQuery for <Company Name>."],
    )
    letter, _ = write(answer, contact_name="Drew Kim")
    blocks = letter.markdown.rstrip("\n").split("\n\n")
    assert blocks[3] == "I am applying for the Data Scientist role."
    assert blocks[4] == "I wrote the SQL pipelines in BigQuery for ."
    assert blocks[5] == "I would welcome a conversation."
    assert not re.search(r"<[^<>\n]*>", letter.markdown)
    assert "placeholder" in " ".join(letter.warnings)


def test_a_closing_that_merely_mentions_best_is_kept():
    letter, _ = write(good_letter(closing="I would bring my best work to the team."))
    assert "I would bring my best work to the team." in letter.markdown


# ---- what the model sees ------------------------------------------------------------


def test_the_prompt_has_the_resume_and_the_posting_but_not_the_senders_contact_details():
    letter, backend = write(contact_name="Drew Kim", self_title="Senior Data Scientist", temperature=0.3)
    [call] = backend.calls
    assert call["model"] == "draft-model" and call["schema"] is CoverLetterDraft and call["temperature"] == 0.3
    assert f"<resume>\n{RESUME.strip()}\n</resume>" in call["system"]
    user = call["user"]
    for expected in ("Company: Ramp", "Role: Data Scientist", "Location: New York, NY", "Team: Growth Data",
                     "Role summary: Analytics role on the growth team.", "- Strong SQL",
                     "- Minimum of 4 years in analytics", "- dbt", "- Drive experimentation",
                     "Sender's title for this role: Senior Data Scientist", "Addressed to: Drew Kim"):
        assert expected in user
    prompt = call["system"] + call["user"]
    for private in ("jordan@example.com", "555 0100", "cal.example", "linkedin.com/in/jordan-example"):
        assert private not in prompt


def test_an_analysis_dict_with_missing_keys_is_read_tolerantly():
    letter, backend = write(analysis={"summary": "Analytics role.", "must_haves": "Strong SQL",
                                      "nice_to_haves": None})
    user = backend.calls[0]["user"]
    assert "Role summary: Analytics role." in user and "- Strong SQL" in user
    assert "would also like" not in user and "will do" not in user
    assert "Team: not stated" in user  # neither the analysis nor the job names a team
    assert letter.markdown.startswith("# Jordan Avery")

    _, backend = write(analysis={})
    assert "Role summary: not stated" in backend.calls[0]["user"]


def test_a_job_analysis_model_is_accepted():
    analysis = JobAnalysis(
        summary="Analytics role.", responsibilities=["Drive experimentation"], must_haves=["Strong SQL"],
        nice_to_haves=["dbt"], seniority="mid", team="Growth Data", reports_to="",
        hiring_manager_titles=[], recruiter_titles=[], named_contacts=[],
    )
    letter, backend = write(analysis=analysis)
    user = backend.calls[0]["user"]
    assert "Team: Growth Data" in user and "- Strong SQL" in user and "- dbt" in user
    assert letter.warnings == []


def test_a_model_failure_is_passed_on_unchanged():
    error = LLMError("Ollama is not running", fatal=True)
    backend = StubBackend(error=error)
    with pytest.raises(LLMError) as raised:
        write_cover_letter(backend, "m", JOB, ANALYSIS, RESUME, SENDER, today=TODAY)
    assert raised.value is error


# ---- checks -------------------------------------------------------------------------


def test_a_grounded_letter_has_nothing_to_check():
    letter, _ = write()
    assert letter.warnings == []
    assert letter.evidence == [
        {"need": "Strong SQL", "resume_quote": "Wrote the SQL pipelines in BigQuery"},
        {"need": "Experimentation", "resume_quote": "ran over 120 A/B tests"},
    ]


def test_invented_short_or_missing_evidence_is_flagged():
    letter, _ = write(good_letter(matches=[Match(need="Payments", resume_quote="Led the fraud team at Stripe")]))
    assert letter.warnings == ['Evidence not found in your resume: "Led the fraud team at Stripe" (for: Payments)']
    letter, _ = write(good_letter(matches=[Match(need="SQL", resume_quote="SQL")]))
    assert letter.warnings == ['Evidence too short to check: "SQL" (for: SQL)']
    letter, _ = write(good_letter(matches=[]))
    assert letter.warnings == ["The model gave no evidence from your resume for its claims."]


def test_numbers_must_come_from_the_resume_or_the_posting():
    ok, _ = write(good_letter(closing="I bring 4 years of analytics work and would welcome a conversation."))
    assert ok.warnings == []  # 4 is in the posting's requirements
    letter, _ = write(good_letter(closing="I cut costs by 35% and ran 1,200 tests."))
    assert letter.warnings == [
        "The number 1200 appears in the letter but not in your resume or the posting.",
        "The number 35 appears in the letter but not in your resume or the posting.",
    ]


def test_stock_wording_is_flagged():
    letter, _ = write(good_letter(opening="I am passionate about leveraging data at Ramp!"))
    assert letter.warnings == ['Stock wording to rewrite: "leverag", "passionate", "!".']


@pytest.mark.parametrize("blank", ["[Company]", "{name}", "<hiring manager>", "your name"])
def test_placeholders_are_flagged(blank):
    letter, _ = write(good_letter(closing=f"I would welcome a conversation with {blank}."))
    assert letter.warnings == ["The text contains what looks like an unfilled placeholder."]


def test_a_long_letter_is_flagged():
    long_body = ["I wrote the SQL pipelines in BigQuery. " * 30, "I own the dbt and Snowflake models. " * 30]
    letter, _ = write(good_letter(body=long_body))
    [warning] = letter.warnings
    assert re.fullmatch(r"The letter is \d+ words; the limit is 400\.", warning)


def test_an_empty_letter_is_flagged():
    letter, _ = write(good_letter(opening="", body=[]))
    assert "The model left the opening empty." in letter.warnings
    assert "The model wrote no body paragraphs." in letter.warnings
