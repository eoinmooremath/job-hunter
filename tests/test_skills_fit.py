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


# ---- links to the resumes, and overlap ---------------------------------------------------

LINKED = Skill.model_validate({
    "id": "teaching", "name": "Teaching", "level": "expert", "years": 15, "areas": ["communication"],
    "links": [{"quote": "Taught eleven university mathematics courses.", "what": "CUNY", "years": 6.5},
              {"quote": "Traveled the country teaching MATLAB to corporate clients.", "what": "MathWorks"}],
})


def test_the_older_single_evidence_line_still_loads():
    assert SKILLS[0].links[0].quote == "Built FastAPI services." and SKILLS[0].evidence == "Built FastAPI services."


def test_evidence_comes_from_the_resume_used_for_the_job():
    posting = facts(must=["Teaching experience"])
    answer = SkillMatches(matches=[match(1, "Teaching experience", "communication", "teaching")])
    # This resume has only the second line, in slightly different punctuation: its own words are kept.
    resume = "## Work\n- **Traveled the country** teaching MATLAB to corporate clients!"
    [check] = fit.check_with_skills(posting, answer, [LINKED], resume)
    assert check.verdict == "met" and check.evidence == "Traveled the country teaching MATLAB to corporate clients"
    assert not check.note
    # A resume showing neither: the credit stands (the list is about you) but the check says so.
    [check] = fit.check_with_skills(posting, answer, [LINKED], "Python and SQL.")
    assert check.verdict == "met" and check.evidence == "Taught eleven university mathematics courses."
    assert check.note == fit.NOT_ON_RESUME


def test_the_not_on_resume_note_is_kept_alongside_other_notes():
    posting = facts(must=["20+ years of teaching"])
    answer = SkillMatches(matches=[match(1, "20+ years of teaching", "communication", "teaching")])
    [check] = fit.check_with_skills(posting, answer, [LINKED], "nothing relevant")
    assert check.verdict == "partly"
    assert check.note.startswith("Asks for 20 years; your list shows 15 years.") and fit.NOT_ON_RESUME in check.note


def write_list(tmp_path, body: str):
    path = tmp_path / "skills.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_part_of_must_name_a_skill_in_the_list(tmp_path):
    path = write_list(tmp_path, "skills:\n  - {id: a, name: A, level: core, part_of: nope}\n")
    with pytest.raises(ValueError, match="a is part_of nope"):
        load_skills(path)
    path = write_list(tmp_path, "skills:\n  - {id: a, name: A, level: core, part_of: b}\n"
                                "  - {id: b, name: B, level: core, part_of: a}\n")
    with pytest.raises(ValueError, match="circle"):
        load_skills(path)


def test_links_are_checked_against_markdown_and_html_resumes(tmp_path):
    from job_hunter.skills import check_links, load_sources

    (tmp_path / "a.md").write_text("# Me\n- Taught **eleven** university mathematics courses.\n", encoding="utf-8")
    (tmp_path / "b.html").write_text("<style>p{color:red}</style><li>Traveled the country <b>teaching</b> "
                                     "MATLAB to corporate&nbsp;clients.</li>", encoding="utf-8")
    path = write_list(tmp_path, f"""
sources:
  md: {tmp_path / 'a.md'}
  html: {tmp_path / 'b.html'}
  gone: {tmp_path / 'missing.md'}
skills:
  - id: teaching
    name: Teaching
    level: expert
    years: 15
    links:
      - {{quote: "Taught eleven university mathematics courses.", years: 6.5}}
      - {{quote: "teaching MATLAB to corporate clients"}}
      - {{quote: "Taught twelve courses."}}
  - id: professor
    name: Professor
    level: core
    years: 20
    part_of: teaching
    links: [{{quote: "Taught eleven", years: 25}}]
  - id: bare
    name: Nothing linked
    level: working
  - id: both
    name: Evidence beside links
    level: core
    evidence: "Not written anywhere."
    links: [{{quote: "Taught eleven"}}]
""")
    skills, sources = load_skills(path), load_sources(path)
    report = check_links(skills, sources)
    assert report.found[("teaching", 0)] == ["md"] and report.found[("teaching", 1)] == ["html"]
    assert report.found[("teaching", 2)] == []
    problems = "\n".join(report.problems)
    assert "resume 'gone' not found" in problems
    assert 'teaching: not in any resume: "Taught twelve courses."' in problems
    assert "professor (20 years) is part_of teaching, which has only 15" in problems
    assert "professor: a link claims 25 years, more than the skill's total of 20" in problems
    assert "bare: no resume line linked" in problems
    assert 'both: evidence not in any resume: "Not written anywhere."' in problems
    # Without a sources section, the resumes from config.yaml are used.
    assert load_sources(write_list(tmp_path, "skills: []\n"), {"x": "x.md"}) == {"x": "x.md"}


def test_cli_skills_prints_the_tree_and_fails_on_a_broken_link(tmp_path, capsys):
    from job_hunter import cli

    (tmp_path / "r.md").write_text("Taught eleven university mathematics courses.\n", encoding="utf-8")
    skills = write_list(tmp_path, f"""
sources: {{resume: {tmp_path / 'r.md'}}}
skills:
  - {{id: teaching, name: Teaching, level: expert, years: 15, areas: [communication],
     note: Roles add up to 12.3 years.,
     links: [{{quote: "Taught eleven university mathematics courses.", what: CUNY}}]}}
  - {{id: professor, name: Professor, level: core, years: 1, part_of: teaching,
     links: [{{quote: "Taught eleven"}}]}}
""")
    config = tmp_path / "config.yaml"
    config.write_text(f"database: {str(tmp_path / 'j.db')!r}\nskills_path: {str(skills)!r}\n", encoding="utf-8")
    assert cli.main(["--config", str(config), "skills"]) == 0
    out = capsys.readouterr().out
    assert "teaching: Teaching" in out and "    professor: Professor" in out  # nested under its parent
    assert "note: Roles add up to 12.3 years." in out and "- CUNY  [resume]" in out
    assert "All 2 links were found" in out
    skills.write_text(skills.read_text(encoding="utf-8").replace('"Taught eleven"', '"Taught twelve"'), encoding="utf-8")
    assert cli.main(["--config", str(config), "skills"]) == 1
    assert 'not in any resume: "Taught twelve"' in capsys.readouterr().out
