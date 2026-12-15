"""The "Your posting, next to my work" list: the posting's own words beside the sender's, each side
checked word for word by code; the redraft command."""

import json
from pathlib import Path

from job_hunter.drafting import MATCH_HEADING, Drafter, assemble, create_drafts, match_block, redraft
from job_hunter.models import EmailDraft, Match

from test_drafting import StubBackend, config, good_draft, seed

POSTING = """What you'll do
- Design and deliver production-grade agents. Build agents that investigate live data.
- Own the agent work; support the whole product. Scope, build, ship, and maintain the agents including the evals.
What you'll bring
- AI and agent engineering experience. You've shipped LLM-based systems people relied on in production."""

MATERIAL = """### AI Engineer, Bravent · client: GSA (May 2026 - Present)
- Built a retrieval-augmented generation (RAG) system for a federal client that answers acquisition questions with exact regulation citations.
- Worked directly with the client from idea to delivery.

### job-hunter, an agentic job-search pipeline (2026)
- Local models on Ollama do the reading and writing, and deterministic code checks every model output."""

PAIRS = [
    Match(need="agents", posting_quote="Design and deliver production-grade agents.",
          resume_quote="Local models on Ollama do the reading and writing, and deterministic code checks every model output"),
    Match(need="ownership", posting_quote="Own the agent work; support the whole product.",
          resume_quote="Worked directly with the client from idea to delivery."),
    Match(need="shipped", posting_quote="You've shipped LLM-based systems people relied on in production",
          resume_quote="Built a retrieval-augmented generation (RAG) system for a federal client"),
]


def test_pairs_are_shown_with_where_the_work_was_done():
    text, problems = match_block(PAIRS, POSTING, MATERIAL)
    assert problems == []
    assert text.startswith(MATCH_HEADING)
    assert '- "Design and deliver production-grade agents."\n  Local models on Ollama' in text
    assert "(job-hunter, an agentic job-search pipeline)" in text
    assert '- "Own the agent work; support the whole product."\n  Worked directly with the client from idea to delivery. (AI Engineer, Bravent)' in text
    assert text.count('\n- "') + text.startswith('- "') == 3


def test_the_posting_words_may_come_in_need_and_one_sentence_of_work_is_shown():
    pairs = [Match(need="Own the agent work; support the whole product", posting_quote="",
                   resume_quote="Worked directly with the client from idea to delivery. Began with only a wish."),
             PAIRS[0]]
    text, problems = match_block(pairs, POSTING, MATERIAL)
    assert '- "Own the agent work; support the whole product"\n  Worked directly with the client from idea to delivery. (AI' in text
    assert "Began with" not in text and problems == []


def test_a_pair_that_is_not_word_for_word_is_left_out():
    made_up = PAIRS[:2] + [Match(need="x", posting_quote="Ten years of Rust required.",
                                 resume_quote="Built a retrieval-augmented generation (RAG) system for a federal client"),
                           Match(need="y", posting_quote="Design and deliver production-grade agents.",
                                 resume_quote="Led a team of forty engineers at Google")]
    text, problems = match_block(made_up, POSTING, MATERIAL)
    assert "Rust" not in text and "Google" not in text
    assert any("not in the posting" in p for p in problems)
    assert any("Google" in p and "not in your resume or projects" in p for p in problems)
    text, problems = match_block(PAIRS[:1] + [made_up[3]], POSTING, MATERIAL)
    assert text == "" and any("not in your resume or projects" in p for p in problems)  # one pair is not a list


def test_the_list_replaces_the_fit_paragraph(tmp_path):
    cfg = config(tmp_path)
    text, _ = match_block(PAIRS, POSTING, MATERIAL)
    body = assemble(good_draft(), "Drew", "disclosure_early", cfg.sender, cfg.outreach, text)
    assert MATCH_HEADING in body and good_draft().fit not in body
    assert body.index("A note on how") < body.index(MATCH_HEADING)  # early: the note comes before the list
    plain = assemble(good_draft(), "Drew", "disclosure_late", cfg.sender, cfg.outreach)
    assert good_draft().fit in plain and MATCH_HEADING not in plain


def test_the_drafter_sends_the_posting_and_projects_and_builds_the_list(tmp_path):
    cfg = config(tmp_path)
    answer = EmailDraft(matches=PAIRS, subject="Agent engineer for Acme",
                        opening="I'm an AI engineer writing about the agent role.", fit="unused")
    backend = StubBackend(answer=answer)
    drafter = Drafter(backend, "m", cfg.sender, cfg.outreach)
    job = {"company": "Acme", "title": "Agent Engineer", "location": "", "team": "", "description": POSTING}
    contact = {"name": "Drew Pinta", "title": "Director", "role": "hiring_manager"}
    from job_hunter.models import JobAnalysis
    analysis = JobAnalysis(summary="Agents.", responsibilities=[], must_haves=[], nice_to_haves=[], seniority="senior",
                           team="", reports_to="", hiring_manager_titles=[], recruiter_titles=[], named_contacts=[])
    draft = drafter.write(job, analysis, contact, "disclosure_late", MATERIAL.split("### job-hunter")[0],
                          projects="### job-hunter" + MATERIAL.split("### job-hunter")[1])
    call = backend.calls[0]
    assert "<posting>" in call["user"] and "Design and deliver production-grade agents." in call["user"]
    assert "<projects>" in call["system"] and "deterministic code checks" in call["system"]
    assert MATCH_HEADING in draft.body and "unused" not in draft.body
    assert not any("not found" in w for w in draft.warnings)  # a project quote counts as evidence


def test_redraft_rewrites_a_draft_and_keeps_the_old_text(tmp_path):
    cfg = config(tmp_path)
    from job_hunter.db import Database
    db = Database(cfg.database)
    seed(db, "Ramp", [("Drew Pinta", "hiring_manager", "drew@ramp.com", "valid", False)])
    first = Drafter(StubBackend(), "m1", cfg.sender, cfg.outreach)
    create_drafts(db, cfg, first, log=lambda _: None)
    email_id = db.emails("draft")[0]["id"]
    second = Drafter(StubBackend(answer=good_draft(subject="A better subject")), "m2", cfg.sender, cfg.outreach)
    redraft(db, cfg, second, email_id, log=lambda _: None)
    row = db.email(email_id)
    assert row["subject"] == "A better subject" and row["model"] == "m2" and row["status"] == "draft"
    text = Path(row["file_path"]).read_text(encoding="utf-8")
    assert "# The previous version:" in text and "Subject: A better subject" in text
    db.decide_email(email_id, "approved")
    import pytest
    with pytest.raises(ValueError, match="only drafts"):
        redraft(db, cfg, second, email_id, log=lambda _: None)
    assert json.loads(row["warnings"]) == []
