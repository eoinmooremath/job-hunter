"""Who a contact is: title rules over the model, real titles from profiles, hiring posts, re-checks.
The cases are the ones that went wrong on real data, with made-up names."""

import json

from job_hunter.db import Database
from job_hunter.models import Candidate, JobPosting, RankedCandidate
from job_hunter.people import (apply_rules, current_role, enrich_from_profiles, hiring_post_query,
                               parse_post_result, recheck_contacts, relation_from_title, same_job)

FDE = {"title": "Forward Deployed Engineer (Agentic Systems) — Founding"}
AI_ENG = {"title": "Applied AI Engineer"}


def test_titles_sort_into_levels():
    cases = {
        "Forward Deployed Engineer": "peer",             # the same job as the opening
        "Member of Technical Staff": "peer",
        "Software Engineer": "peer",
        "New York, New York, United States": "unknown",  # a place, not a title
        "Codex": "unknown",
        "US": "unknown",
        "": "unknown",
        "Lead Technical Recruiter": "recruiter",
        "Senior Talent Acquisition Partner, Platforms Engineering": "recruiter",
        "Head of Engineering @Ramp": "director",
        "Director of Engineering": "director",
        "Senior Manager, IT Enterprise Applications Engineering": "manager",
        "Engineering Manager, Applied AI": "manager",
        "CTO & Co-founder": "executive",
        "Managing Director": "executive",
        "VP of Engineering": "executive",
    }
    for title, expected in cases.items():
        assert relation_from_title(title, FDE["title"]) == expected, title
    assert relation_from_title("Applied AI Lead", "Applied AI Lead") == "peer"  # a lead with the job's own title
    assert same_job("Senior Forward Deployed Software Engineer", FDE["title"])


def ranked(role="hiring_manager", score=95, reason="Leads the team."):
    return RankedCandidate(index=0, role=role, score=score, reason=reason)


def test_rules_overrule_the_models_label():
    peer, relation = apply_rules(ranked(reason="Is a peer on the team."), Candidate(name="A B", title="Forward Deployed Engineer"), FDE)
    assert relation == "peer" and peer.role == "other" and peer.score <= 35 and "individual contributor" in peer.reason
    rec, relation = apply_rules(ranked(), Candidate(name="A B", title="Lead Technical Recruiter"), AI_ENG)
    assert relation == "recruiter" and rec.role == "recruiter"
    exec_, relation = apply_rules(ranked(score=85), Candidate(name="A B", title="Managing Director"), AI_ENG)
    assert relation == "executive" and exec_.role == "hiring_manager" and exec_.score == 70
    other, relation = apply_rules(ranked(role="other", score=60), Candidate(name="A B", title="Director of Sales"), AI_ENG)
    assert relation == "unrelated" and other.role == "other"
    unknown, relation = apply_rules(ranked(score=95), Candidate(name="A B", title="New York, New York, United States"), AI_ENG)
    assert relation == "unknown" and unknown.score == 60 and "title not known" in unknown.reason
    # A peer who says they are hiring, or whom the posting names, is still worth writing to.
    hiring, _ = apply_rules(ranked(score=70), Candidate(name="A B", title="Software Engineer", hiring=True), AI_ENG)
    assert hiring.role == "hiring_manager" and "says they are hiring" in hiring.reason
    named, _ = apply_rules(ranked(score=70), Candidate(name="A B", title="Software Engineer", found_via="posting"), AI_ENG)
    assert named.role == "hiring_manager"
    boosted, _ = apply_rules(ranked(score=70), Candidate(name="A B", title="Engineering Manager", hiring=True), AI_ENG)
    assert boosted.score == 90  # 70 + 5 for a manager + 15 for hiring


PROFILE = {
    "firstName": "Pat", "lastName": "Lead", "publicIdentifier": "pat-lead", "headline": "Engineering at Acme. We're hiring!",
    "experience": [
        {"position": "Head of Applied AI", "companyName": "Acme", "startDate": {"text": "Aug 2019"}, "endDate": None},
        {"position": "Engineer", "companyName": "Oldco", "startDate": {"text": "2014"}, "endDate": {"text": "2015"}},
    ],
}
GONE = {"firstName": "Sam", "lastName": "Gone", "publicIdentifier": "sam-gone", "headline": "Engineer at Newco",
        "experience": [{"position": "Engineer", "companyName": "Newco", "endDate": None},
                       {"position": "Engineer", "companyName": "Acme", "endDate": {"text": "2025"}}]}


def test_current_role_reads_the_profile():
    from job_hunter.research import clean_profile

    assert current_role(clean_profile(PROFILE), "Acme") == ("Head of Applied AI", "current")
    assert current_role(clean_profile(GONE), "Acme") == ("", "left")
    assert current_role({"experience": [], "headline": "Builder"}, "Acme") == ("", "unknown")
    # A bare "Engineering" position: the description's first line holds the real title.
    bare = {"headline": "Engineering at Acme", "experience": [
        {"title": "Engineering", "company": "Acme", "end": "Present", "description": "Head of Applied AI\nFounding Engineer"}]}
    assert current_role(bare, "Acme") == ("Head of Applied AI", "current")


def test_profiles_replace_search_titles_and_drop_people_who_left():
    people = [Candidate(name="Pat Lead", title="New York, New York, United States", linkedin_url="https://www.linkedin.com/in/pat-lead/"),
              Candidate(name="Sam Gone", title="Engineer", linkedin_url="https://linkedin.com/in/sam-gone"),
              Candidate(name="Kim Unread", title="Director of AI", linkedin_url="https://linkedin.com/in/kim-unread")]
    asked = []

    def actor(urls):
        asked.append(urls)
        return [PROFILE, GONE]

    out = enrich_from_profiles(people, "Acme", actor, limit=10)
    assert len(asked) == 1 and len(asked[0]) == 3  # one run for everyone
    assert [p.name for p in out] == ["Pat Lead", "Kim Unread"]
    assert out[0].title == "Head of Applied AI" and out[0].title_source == "profile" and out[0].hiring
    assert out[1].title == "Director of AI" and out[1].title_source == ""  # no profile came back: kept as is

    def broken(urls):
        from job_hunter.http import ApiError
        raise ApiError("apify", 402, "out of credit")

    assert enrich_from_profiles(people[:1], "Acme", broken, limit=10)[0].title == "Head of Applied AI"


def test_hiring_posts_name_their_authors():
    assert hiring_post_query("Acme", "Senior Applied AI Engineer") == 'site:linkedin.com/posts "Acme" hiring "Applied AI Engineer"'
    item = {"link": "https://www.linkedin.com/posts/pat-lead_hiring-ai-activity-7123", "title": "Pat Lead on LinkedIn: We're hiring at Acme",
            "snippet": "My team at Acme is hiring an Applied AI Engineer in New York."}
    author = parse_post_result(item, "Acme")
    assert author.name == "Pat Lead" and author.linkedin_url == "https://www.linkedin.com/in/pat-lead"
    assert author.hiring and author.found_via == "hiring_post"
    assert parse_post_result({**item, "snippet": "Great quarter.", "title": "Pat Lead on LinkedIn: Acme"}, "Acme") is None
    assert parse_post_result({**item, "link": "https://www.linkedin.com/in/pat-lead"}, "Acme") is None


def test_recheck_relabels_and_warns_on_drafts(tmp_path):
    db = Database(tmp_path / "jh.db")
    job_id, _ = db.upsert_job(JobPosting(source="t", source_id="1", company="Acme", title="Applied AI Engineer", description="x"))
    for name, title, url in (("Pat Lead", "New York, New York, United States", "https://linkedin.com/in/pat-lead"),
                             ("Sam Gone", "Engineer", "https://linkedin.com/in/sam-gone"),
                             ("Ari Peer", "Applied AI Engineer", "https://linkedin.com/in/ari-peer")):
        db.save_contact(job_id, Candidate(name=name, title=title, linkedin_url=url, email=f"{name[:3].lower()}@acme.com",
                                          email_status="valid", found_via="web_search"), "hiring_manager", 95, "Leads it.", "hunter")
    rows = {r["name"]: r for r in db.contacts(job_id)}
    for row in rows.values():
        db.add_email(job_id, row["id"], row["email"], "disclosure_late", "m", "s", "b", "[]", "[]")
    counts = recheck_contacts(db, db.contacts(job_id), lambda urls: [PROFILE, GONE], log=lambda _: None)
    assert counts == {"director": 1, "left": 1, "peer": 1}
    after = {r["name"]: r for r in db.contacts(job_id)}
    assert after["Pat Lead"]["title"] == "Head of Applied AI" and after["Pat Lead"]["relation"] == "director"
    assert after["Pat Lead"]["hiring"] == 1 and after["Pat Lead"]["role"] == "hiring_manager"
    assert after["Sam Gone"]["relation"] == "left" and after["Sam Gone"]["role"] == "other"
    assert after["Ari Peer"]["relation"] == "peer" and after["Ari Peer"]["role"] == "other"
    warnings = {r["contact_id"]: json.loads(r["warnings"]) for r in db.conn.execute("SELECT contact_id, warnings FROM emails")}
    assert warnings[rows["Pat Lead"]["id"]] == []
    assert "past employer" in warnings[rows["Sam Gone"]["id"]][0]
    assert "likely a peer" in warnings[rows["Ari Peer"]["id"]][0]
    recheck_contacts(db, db.contacts(job_id), lambda urls: [PROFILE, GONE], log=lambda _: None)  # twice: no duplicates
    again = json.loads(db.conn.execute("SELECT warnings FROM emails WHERE contact_id = ?", (rows["Ari Peer"]["id"],)).fetchone()[0])
    assert len(again) == 1
