"""Lead briefs: file naming, finding a brief by contact id, reading and checking one.

Every person here is made up.
"""

from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path

import pytest

from job_hunter import leads
from job_hunter.db import Database
from job_hunter.models import Candidate, JobPosting

GOOD_BRIEF = """\
---
contact_id: 1
contact_ids: [1, 3]
name: Jane Doe
company: Example Corp
job_id: 1
linkedin_url: https://www.linkedin.com/in/janedoe-example
identity: confirmed
researched: 2026-12-14
---

# Jane Doe, Example Corp

Leads the applied AI team the role sits in.

## Who they are
- Engineering manager, Applied AI, since 2024 [S1]
- Studied computer science at Example University [S1]

## The company
- Website: https://example.com, spend management for finance teams [S4]

## What they have made or said in public
- "Shipping agents to finance teams", Example Conf, 2025: argues for small evals first [S2]

## Common ground with the user
- Both taught before industry: her TA years [S1]; the user's lecturing (data/master_resume.md)

## Communication style
- Short, concrete posts about what shipped and what broke [S3]

## Openers
1. Your Example Conf talk on starting with small evals matched how I tested a RAG system [S2]
2. Your post on the agent rollout [S3]

## Uncertain or left out
- A GitHub account with the same name, not confirmed as hers.

## Sources
- [S1] https://www.linkedin.com/in/janedoe-example (LinkedIn profile, read 2026-12-14)
- [S2] https://conf.example.com/2025/talks/agents (talk page)
- [S3] https://blog.example.com/agent-rollout (team blog post)
- [S4] https://example.com (company website)
"""


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "data" / "job_hunter.db"
    db = Database(path)
    first, _ = db.upsert_job(JobPosting(source="test", source_id="a", company="Example Corp",
                                        title="Applied AI Engineer", description="x", team="Applied AI",
                                        url="https://jobs.example.com/a"))
    second, _ = db.upsert_job(JobPosting(source="test", source_id="b", company="Example Corp",
                                         title="ML Engineer", description="y"))
    url = "https://www.linkedin.com/in/janedoe-example"
    db.save_contact(first, Candidate(name="Jane Doe", title="Engineering Manager", linkedin_url=url,
                                     email="jane@examplecorp.com"), "hiring_manager", 90, "runs the team", "hunter")
    db.save_contact(first, Candidate(name="Sam Roe", title="Recruiter", email="sam@gmail.com"), "recruiter", 50,
                    "recruits", "hunter", do_not_contact=True)
    # The same person found again for the second job, with a trailing slash on the URL.
    db.save_contact(second, Candidate(name="Jane Doe", title="Engineering Manager", linkedin_url=url + "/"),
                    "hiring_manager", 80, "runs the team", "hunter")
    db.close()
    resumes = tmp_path / "data" / "resumes"
    resumes.mkdir()
    (resumes / "ai_engineer.md").write_text("# Me\n", encoding="utf-8")
    return path


def conn_for(db_path: Path):
    return leads.open_db(db_path)


def test_slugify_and_filename():
    assert leads.slugify("Zoë O'Brien-Smith") == "zoe-obrien-smith"
    assert leads.slugify("!!!") == "contact"
    assert leads.brief_filename(12, "Jane  Doe") == "12-jane-doe.md"


def test_find_brief_file_does_not_confuse_ids(tmp_path: Path):
    (tmp_path / "12-jane-doe.md").write_text("x", encoding="utf-8")
    assert leads.find_brief_file(tmp_path, 1) is None
    assert leads.find_brief_file(tmp_path, 12).name == "12-jane-doe.md"
    assert leads.find_brief_file(tmp_path / "missing", 12) is None


def test_contact_card(db_path: Path):
    with closing(leads.open_db(db_path)) as conn:
        card = leads.contact_card(conn, 1, db_path)
    assert card["name"] == "Jane Doe"
    assert card["company"] == "Example Corp"
    assert card["job"]["title"] == "Applied AI Engineer"
    assert card["job"]["about"] == "x"                       # the posting's text, for the company part
    assert card["company_domain"] == "examplecorp.com"       # from the work address; the address itself is not given
    assert leads.contact_card(conn_for(db_path), 2, db_path)["company_domain"] == ""   # free mail says nothing
    assert card["same_person_other_jobs"] == [{"contact_id": 3, "job_id": 2, "job_title": "ML Engineer"}]
    assert card["brief_path"].endswith("data/leads/1-jane-doe.md")
    assert card["brief_exists"] is False
    assert any(p.endswith("resumes/ai_engineer.md") for p in card["your_material"])
    assert "jane@" not in json.dumps(card)


def test_one_brief_serves_the_same_person_under_another_id(db_path: Path):
    leads_dir = leads.leads_dir_for(db_path)
    leads_dir.mkdir()
    (leads_dir / "1-jane-doe.md").write_text(GOOD_BRIEF, encoding="utf-8")
    with closing(leads.open_db(db_path)) as conn:
        assert leads.same_person_ids(conn, 3) == [3, 1]
        assert leads.find_brief(conn, leads_dir, 3).name == "1-jane-doe.md"
        assert leads.find_brief(conn, leads_dir, 2) is None
        assert leads.contact_card(conn, 3, db_path)["brief_exists"] is True


def test_database_is_opened_read_only(db_path: Path):
    import sqlite3
    with closing(leads.open_db(db_path)) as conn:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM contacts")


def test_parse_and_check_a_good_brief():
    brief = leads.parse_brief(GOOD_BRIEF)
    assert brief.meta["contact_ids"] == [1, 3]
    assert brief.sources["S2"] == "https://conf.example.com/2025/talks/agents"
    assert len(brief.openers) == 2
    assert brief.section("Common ground").startswith("- Both taught")
    assert leads.check_brief(brief) == []


def test_check_catches_what_must_be_fixed():
    bad = (GOOD_BRIEF
           .replace("matched how I tested a RAG system [S2]", "matched how I tested a RAG system")
           .replace("broke [S3]", "broke [S9]")
           .replace("since 2024 [S1]", "since 2024")
           .replace("identity: confirmed", "identity: probably")
           .replace("Studied computer science", "Call 212-555-0143 or jane@example.com; studied"))
    problems = leads.check_brief(leads.parse_brief(bad))
    joined = "\n".join(problems)
    assert "opener 1 cites no source" in joined
    assert "S9 is cited but not in the sources list" in joined
    assert "a point with no source: - Engineering manager" in joined
    assert "identity is 'probably'" in joined
    assert "phone number" in joined
    assert "email address" in joined


def test_check_wants_every_section_and_some_sources():
    problems = leads.check_brief(leads.parse_brief("---\nname: X\n---\n# X\n## Who they are\n- a\n"))
    joined = "\n".join(problems)
    assert "no '## Openers' section" in joined
    assert "sources list is empty" in joined
    assert "front matter has no 'identity'" in joined
    assert "0 openers" in joined


def test_drafting_view_spells_out_each_openers_source():
    text = leads.for_drafting(leads.parse_brief(GOOD_BRIEF, path="data/leads/1-jane-doe.md"))
    assert "identity confirmed" in text
    assert "source: https://conf.example.com/2025/talks/agents" in text
    assert "Do not use (uncertain or left out):" in text


def test_command_line(db_path: Path, capsys):
    leads_dir = leads.leads_dir_for(db_path)
    assert leads.main(["--db", str(db_path), "show", "1"]) == 1
    assert leads.main(["--db", str(db_path), "card", "2"]) == 2          # do-not-contact
    assert leads.main(["--db", str(db_path), "card", "99"]) == 1
    leads_dir.mkdir()
    (leads_dir / "1-jane-doe.md").write_text(GOOD_BRIEF, encoding="utf-8")
    capsys.readouterr()
    assert leads.main(["--db", str(db_path), "check", "3"]) == 0
    assert leads.main(["--db", str(db_path), "show", "3", "--json"]) == 0
    out = capsys.readouterr().out
    data = json.loads(out[out.index("{"):])
    assert data["openers"][0]["sources"] == ["https://conf.example.com/2025/talks/agents"]
    assert leads.main(["--db", str(db_path), "list"]) == 0
    listing = capsys.readouterr().out
    assert "1-jane-doe.md" in listing and "do-not-contact" in listing


def test_only_the_strict_check_wants_the_company_section():
    older = GOOD_BRIEF.replace("## The company\n- Website: https://example.com, spend management for finance teams [S4]\n", "")
    brief = leads.parse_brief(older)
    assert leads.check_brief(brief) == []
    assert leads.check_brief(brief, strict=True) == ["no '## The company' section"]
