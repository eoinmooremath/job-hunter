"""The fit score is counted by code from a checklist; the model only judges one requirement at a time."""

from job_hunter.fit import check_requirements, fit_score, requirements, tally, thrown_out
from job_hunter.models import FitJudgements, Judgement, PostingFacts, RequirementCheck
from job_hunter.text import find_passage

RESUME = """\
# Jordan Avery

- Built a **retrieval-augmented generation** system over 336,183 passages, answering with exact citations.
- Languages: Python, SQL, TypeScript.
- Led a team of four engineers (2021 - 2024).
"""


def facts(must, nice=()) -> PostingFacts:
    return PostingFacts(
        summary="Builds AI systems.", responsibilities=[], must_haves=list(must), nice_to_haves=list(nice),
        seniority="senior", team="", reports_to="", hiring_manager_titles=[], recruiter_titles=[], named_contacts=[],
    )


def judged(*rows) -> FitJudgements:
    return FitJudgements(judgements=[
        Judgement(number=number, requirement=requirement, evidence=evidence, verdict=verdict)
        for number, requirement, evidence, verdict in rows
    ])


def check(required: bool, verdict: str) -> RequirementCheck:
    return RequirementCheck(requirement="x", required=required, verdict=verdict)


def test_requirements_are_listed_once_with_required_ones_first():
    posting = facts(["Python", "  RAG   systems "], ["python.", "Kubernetes", ""])
    assert requirements(posting) == [("Python", True), ("RAG systems", True), ("Kubernetes", False)]


def test_a_claim_counts_only_when_its_quote_is_in_the_resume():
    posting = facts(["RAG systems", "Python", "Kubernetes", "Team leadership"])
    answer = judged(
        # Punctuation, markdown, case and line breaks do not hide a real passage.
        (1, "RAG systems", "built a retrieval-augmented generation system over 336,183 passages", "met"),
        (2, "Python", "Python", "met"),
        # Invented, and a real word buried inside a longer one, are both refused.
        (3, "Kubernetes", "Deployed services on Kubernetes", "met"),
        (4, "Team leadership", "Led a team of fourteen engineers", "partly"),
    )
    checks = check_requirements(posting, answer, RESUME)
    assert [(c.verdict, c.claimed) for c in checks] == [
        ("met", "met"), ("met", "met"), ("missing", "met"), ("missing", "partly"),
    ]
    # The evidence kept is the resume's own wording, without its markdown.
    assert checks[0].evidence == "Built a retrieval-augmented generation system over 336,183 passages"
    assert checks[1].evidence == "Python" and checks[1].note == "" and checks[2].evidence == ""
    assert checks[2].note == 'The model called this met, but its quote is not in the resume: "Deployed services on Kubernetes"'
    assert thrown_out(checks) == 2
    # "Type" is not a word of the resume, although "TypeScript" contains it.
    [partial_word] = check_requirements(facts(["Typing"]), judged((1, "Typing", "Type", "met")), RESUME)
    assert partial_word.verdict == "missing"


def test_a_quote_with_changed_word_endings_still_finds_the_passage():
    # Small models often change the tense or number of a word while copying it.
    posting = facts(["RAG systems", "Team leadership"])
    answer = judged(
        (1, "RAG systems", "built a retrieval-augmented generation systems over 336,183 passage", "met"),
        # "Leads" for "Led" is a different word, not a different ending: still refused.
        (2, "Team leadership", "Leads a team of four engineers", "met"),
    )
    rag, team = check_requirements(posting, answer, RESUME)
    assert (rag.verdict, rag.evidence) == ("met", "Built a retrieval-augmented generation system over 336,183 passages")
    assert (team.verdict, team.claimed) == ("missing", "met")


def test_find_passage_tolerates_endings_but_not_other_changes():
    resume = "- Designs and ships RAG systems; verified every answer.\n- Managed 4 engineers. Studied **state** law."
    assert find_passage("Designed and ship RAG system", resume) == "Designs and ships RAG systems"
    assert find_passage("verifies every answers", resume) == "verified every answer"
    assert find_passage("managing 4 engineers", resume) == "Managed 4 engineers"
    assert find_passage("studies stated law", resume) == "Studied state law"  # markdown dropped
    assert find_passage("Designs and ships RAG systems verified", resume) == "Designs and ships RAG systems; verified"
    # A different word, number, order, an extra or a missing word: no passage.
    assert find_passage("Designs and builds RAG systems", resume) == ""
    assert find_passage("Managed 40 engineers", resume) == ""
    assert find_passage("ships and designs RAG systems", resume) == ""
    assert find_passage("Designs and ships many RAG systems", resume) == ""
    assert find_passage("Designs ships RAG systems", resume) == ""
    assert find_passage("", resume) == find_passage("...", resume) == ""


def test_a_claim_with_no_quote_does_not_count_and_missing_needs_none():
    posting = facts(["Python", "Go"])
    answer = judged((1, "Python", "  ", "met"), (2, "Go", "Languages: Python, SQL", "missing"))
    python, go = check_requirements(posting, answer, RESUME)
    assert (python.verdict, python.note) == ("missing", "The model called this met but quoted nothing from the resume.")
    assert (go.verdict, go.claimed, go.evidence, go.note) == ("missing", "missing", "", "")
    assert thrown_out([python, go]) == 1


def test_requirements_the_model_skipped_repeated_or_invented_are_handled():
    posting = facts(["Python", "SQL", "Kubernetes"])
    answer = judged(
        (1, "Python", "Languages: Python", "met"),
        (1, "Python", "", "missing"),  # a second answer for the same requirement is ignored
        (9, "Rust", "Languages: Python", "met"),  # not in the list
        (0, "Something else", "Languages: Python", "met"),  # not in the list either
    )
    python, sql, kubernetes = check_requirements(posting, answer, RESUME)
    assert python.verdict == "met"
    assert (sql.verdict, sql.claimed, sql.note) == ("missing", None, "The model gave no answer for this one.")
    assert kubernetes.claimed is None
    assert thrown_out([python, sql, kubernetes]) == 0


def test_a_misnumbered_answer_is_matched_by_its_copied_text():
    posting = facts(["Python", "SQL"])
    # Both numbers are wrong, and one would point at the other requirement.
    answer = judged((2, "python", "Languages: Python", "met"), (5, "SQL", "", "missing"))
    python, sql = check_requirements(posting, answer, RESUME)
    assert (python.verdict, sql.verdict, sql.claimed) == ("met", "missing", "missing")
    # With reworded text, the number is what is left to go on.
    [by_number] = check_requirements(facts(["Python"]), judged((1, "Knows Python well", "Python, SQL", "partly")), RESUME)
    assert by_number.verdict == "partly"


def test_score_weights_required_three_to_one_and_partly_as_forty_percent():
    assert fit_score([check(True, "met"), check(True, "met")]) == 100
    assert fit_score([check(True, "missing"), check(False, "missing")]) == 0
    # 6 required: 4 met, 1 partly, 1 missing = 13.2 of 18. 4 preferred: 1 met = 1 of 4. 14.2 / 22.
    mixed = [check(True, "met")] * 4 + [check(True, "partly"), check(True, "missing")] \
        + [check(False, "met")] + [check(False, "missing")] * 3
    assert fit_score(mixed) == 65
    # Every required item met and no preferred one still falls short of 100.
    assert fit_score([check(True, "met")] * 6 + [check(False, "missing")] * 4) == 82
    # Halves round up rather than to the nearest even number: 2.2 of 4 points is 55.
    assert fit_score([check(True, "partly"), check(False, "met")]) == 55
    assert fit_score([check(False, "partly")]) == 40  # preferred items alone still give a score


def test_a_required_item_far_beyond_your_years_caps_the_score():
    short = check(True, "missing")
    short.too_few_years = True
    assert fit_score([check(True, "met")] * 9 + [short]) == 40
    preferred = check(False, "missing")
    preferred.too_few_years = True
    assert fit_score([check(True, "met")] * 9 + [preferred]) == 96  # only a required item caps it


def test_nothing_to_count_gives_no_score():
    assert fit_score([]) is None
    assert check_requirements(facts([]), judged((1, "Python", "Python", "met")), RESUME) == []
    assert tally([]) == ""


def test_tally_reads_as_one_line():
    checks = [check(True, "met")] * 5 + [check(True, "partly"), check(True, "missing")] \
        + [check(False, "met")] * 2 + [check(False, "missing")] * 2
    assert tally(checks) == "5 of 7 required met, 1 partly; 2 of 4 preferred met"
    assert tally([check(True, "missing")]) == "0 of 1 required met"
