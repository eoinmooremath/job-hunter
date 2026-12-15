"""Scoring from the user's own skills list: the model names skills, the code decides the credit."""

import pytest

from job_hunter import fit
from job_hunter.llm import Analyst
from job_hunter.models import PostingFacts, SkillMatch, SkillMatches
from job_hunter.skills import Skill, load_skills

SKILLS = [
    Skill(id="python", name="Python", level="core", years=2, areas=["software", "data"], evidence="Built FastAPI services."),
    Skill(id="swe", name="Software engineering", level="core", years=2, areas=["software"], evidence="Shipped production code."),
    Skill(id="teaching", name="Teaching and presenting", level="expert", years=15, areas=["communication"],
          evidence="Taught eleven courses."),
    Skill(id="java", name="Java", level="working", years=0.5, areas=["software"], evidence="Moved a prototype to Java."),
    Skill(id="pytorch", name="PyTorch", level="exposure", years=0, areas=["ai"], evidence="A personal project."),
]


def facts(must=(), nice=()) -> PostingFacts:
    return PostingFacts(
        summary="s", responsibilities=[], must_haves=list(must), nice_to_haves=list(nice), seniority="senior",
        team="", reports_to="", hiring_manager_titles=[], recruiter_titles=[], named_contacts=[],
    )


def match(number, requirement, area, *ids, closeness=None) -> SkillMatch:
    return SkillMatch(number=number, requirement=requirement, area=area, skill_ids=list(ids),
                      closeness=closeness or ("same" if ids else "none"))


def test_a_related_skill_earns_partly_at_most():
    checks = fit.check_with_skills(facts(must=["Executive presentations", "Python"]), SkillMatches(matches=[
        match(1, "Executive presentations", "communication", "teaching", closeness="related"),
        match(2, "Python", "software", "java", closeness="related"),
    ]), SKILLS)
    assert [c.verdict for c in checks] == ["partly", "partly"]  # java is already only partly
    assert "related, not the same" in checks[0].note


def test_sales_requirements_cannot_be_met_by_client_work():
    skills = SKILLS + [Skill(id="client", name="Client delivery", level="core", years=2, areas=["customer"])]
    checks = fit.check_with_skills(facts(must=["Closing complex B2B deals"]), SkillMatches(matches=[
        match(1, "Closing complex B2B deals", "sales", "client"),
    ]), skills)
    assert checks[0].verdict == "missing" and "does not count toward sales" in checks[0].note


def test_levels_decide_the_verdict_not_the_model():
    posting = facts(must=["Python", "Java", "PyTorch", "Rust"])
    answer = SkillMatches(matches=[
        match(1, "Python", "software", "python"),
        match(2, "Java", "software", "java"),
        match(3, "PyTorch", "ai", "pytorch"),
        match(4, "Rust", "software"),
    ])
    checks = fit.check_with_skills(posting, answer, SKILLS)
    assert [c.verdict for c in checks] == ["met", "partly", "missing", "missing"]
    assert checks[0].skill == "python" and checks[0].evidence == "Built FastAPI services."
    assert "exposure only" in checks[2].note


def test_teaching_never_counts_toward_engineering():
    posting = facts(must=["10+ years of software engineering", "Excellent communicator"])
    answer = SkillMatches(matches=[
        match(1, "10+ years of software engineering", "software", "teaching"),
        match(2, "Excellent communicator", "communication", "teaching"),
    ])
    checks = fit.check_with_skills(posting, answer, SKILLS)
    assert checks[0].verdict == "missing" and "does not count toward software" in checks[0].note
    assert checks[1].verdict == "met"
    assert fit.thrown_out(checks) == 1  # the model's stretch is counted as overruled


@pytest.mark.parametrize("requirement, verdict", [
    ("2+ years of Python", "met"),
    ("3 years of Python", "partly"),  # 2 of 3: at least half, so capped at partly
    ("5+ years of Python", "missing"),  # 2 of 5: under half
    ("3-5 years of Python", "partly"),  # a range asks for its lower end
])
def test_years_are_compared_by_the_code(requirement, verdict):
    checks = fit.check_with_skills(facts(must=[requirement]),
                                   SkillMatches(matches=[match(1, requirement, "software", "python")]), SKILLS)
    assert checks[0].verdict == verdict


def test_years_asked_is_read_from_the_requirement_text():
    assert fit.years_asked("5+ years building ML systems") == 5
    assert fit.years_asked("At least 3 yrs of Go") == 3
    assert fit.years_asked("7 or more years of experience") == 7
    assert fit.years_asked("2-4 years in a startup") == 2
    assert fit.years_asked("Experience with Kubernetes") == 0


def test_unknown_ids_skips_and_misnumbering_are_handled():
    posting = facts(must=["Python"], nice=["Java"])
    answer = SkillMatches(matches=[
        match(7, "Java", "software", "java"),  # wrong number, right text
        match(1, "Python", "software", "made_up_id"),
    ])
    checks = fit.check_with_skills(posting, answer, SKILLS)
    assert [(c.requirement, c.verdict) for c in checks] == [("Python", "missing"), ("Java", "partly")]
    only_one = fit.check_with_skills(posting, SkillMatches(matches=[match(1, "Python", "software", "python")]), SKILLS)
    assert only_one[1].verdict == "missing" and "no answer" in only_one[1].note


def test_the_strongest_usable_skill_wins():
    checks = fit.check_with_skills(facts(must=["Backend engineering"]), SkillMatches(matches=[
        match(1, "Backend engineering", "software", "java", "teaching", "swe"),
    ]), SKILLS)
    assert checks[0].verdict == "met" and checks[0].skill == "swe"


class Backend:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def ask(self, model, system, user, schema, temperature=0.0):
        self.calls.append({"system": system, "user": user, "schema": schema})
        return self.answer


def test_the_analyst_shows_skills_without_levels_and_asks_for_matches():
    backend = Backend(SkillMatches(matches=[match(1, "Python", "software", "python")]))
    analyst = Analyst(backend, "m", skills=SKILLS)
    checks = analyst.score_fit({"title": "AI Engineer", "company": "Acme"}, facts(must=["Python"]), "resume text")
    [call] = backend.calls
    assert call["schema"] is SkillMatches
    assert "python: Python [areas: software, data]" in call["system"]
    assert "core" not in call["system"].split("<skills>")[1]  # levels stay hidden from the model
    assert checks[0].verdict == "met"


def test_load_skills(tmp_path):
    assert load_skills(tmp_path / "missing.yaml") == []
    path = tmp_path / "skills.yaml"
    path.write_text("skills:\n  - {id: a, name: A, level: core, years: 1, areas: [ai]}\n"
                    "  - {id: a, name: B, level: working, areas: [software]}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="repeated: a"):
        load_skills(path)
