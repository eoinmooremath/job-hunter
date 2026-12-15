"""Saving answers the user typed into a form back to applicant.yaml, comments and all."""

import pytest
import yaml

from job_hunter.applying.forms import FormField, Option
from job_hunter.applying.profile import load_applicant
from job_hunter.applying.remember import Given, remember

APPLICANT = """\
# Your standard answers (a comment that must survive).
name: Alex Example
email: alex@example.com

# Answers to recurring questions.
answers: []

demographics:
  gender: ""     # as you would pick it
  race: ""
  veteran: ""

consents:
  agree_to_all: false
"""


def field(label, kind="select", voluntary=False, key="q"):
    return FormField(key=key, label=label, kind=kind, voluntary=voluntary,
                     options=[Option(label="Yes", value="1"), Option(label="No", value="0")])


def test_saves_demographics_and_answers_and_keeps_comments(tmp_path):
    path = tmp_path / "applicant.yaml"
    path.write_text(APPLICANT, encoding="utf-8")
    saved = remember(path, [
        Given(field("Gender", voluntary=True), "Male"),
        Given(field("Veteran Status", voluntary=True), "I am not a protected veteran"),
        Given(field("Do you have experience launching AI Agents into production?"), "Yes"),
        Given(field("Are you authorized to work in the US?"), ""),  # unanswered: skipped
    ])
    assert len(saved) == 3
    text = path.read_text(encoding="utf-8")
    assert "a comment that must survive" in text and "# Answers to recurring questions." in text
    me = load_applicant(path)
    assert me.demographics.gender == "Male" and me.demographics.veteran == "I am not a protected veteran"
    assert me.demographics.race == "" and me.consents.agree_to_all is False
    assert [(a.match, a.answer) for a in me.answers] == [
        (["Do you have experience launching AI Agents into production?"], "Yes")]


def test_a_second_save_replaces_the_same_question(tmp_path):
    path = tmp_path / "applicant.yaml"
    path.write_text(APPLICANT, encoding="utf-8")
    question = field("Will you need sponsorship?")
    remember(path, [Given(question, "No")])
    remember(path, [Given(question, "Yes"), Given(field("Pronouns", kind="text"), "he/him")])
    me = load_applicant(path)
    assert [(a.match, a.answer) for a in me.answers] == [(["Will you need sponsorship?"], "Yes")]
    assert me.demographics.pronouns == "he/him"  # added to the demographics block
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["demographics"]["pronouns"] == "he/him"


def test_quotes_and_odd_characters_survive(tmp_path):
    path = tmp_path / "applicant.yaml"
    path.write_text(APPLICANT, encoding="utf-8")
    remember(path, [Given(field('Why "us"? # really'), 'Because: "agents" # and more')])
    assert load_applicant(path).answers[0].answer == 'Because: "agents" # and more'


def test_nothing_given_changes_nothing(tmp_path):
    path = tmp_path / "applicant.yaml"
    path.write_text(APPLICANT, encoding="utf-8")
    assert remember(path, [Given(field("Gender", voluntary=True), "  ")]) == []
    assert path.read_text(encoding="utf-8") == APPLICANT


def test_a_missing_file_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        remember(tmp_path / "nope.yaml", [Given(field("Gender", voluntary=True), "Male")])
