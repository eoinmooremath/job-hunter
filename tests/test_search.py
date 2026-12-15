"""The web-search people finder, against results shaped like Google's for LinkedIn profiles."""

import httpx

from job_hunter.config import ContactSettings
from job_hunter.contacts import find_contacts
from job_hunter.db import Database
from job_hunter.hunter import Hunter
from job_hunter.models import CandidateRanking, JobAnalysis, JobPosting, RankedCandidate
from job_hunter.search import SerpApi, build_queries, clean_name, find_people, parse_result


def analysis(**overrides) -> JobAnalysis:
    base = dict(
        summary="Builds models.", responsibilities=[], must_haves=[], nice_to_haves=[], seniority="mid",
        team="Data", reports_to="", hiring_manager_titles=["Head of Data", "VP of Data", "Director of Data Science"],
        recruiter_titles=["Technical Recruiter"], named_contacts=[],
    )
    return JobAnalysis(**{**base, **overrides})


MANAGER_RESULTS = [
    # The profile line arrives as rich-snippet extensions.
    {"title": "Ian Macomber - Data at Ramp", "link": "https://www.linkedin.com/in/ian-macomber?trk=x",
     "snippet": "Head of Data. Ramp. Feb 2022 - Apr 2026.",
     "rich_snippet": {"top": {"extensions": ["9.6K+ followers", "New York, New York, United States", "VP, Data", "Ramp"]}}},
    # The profile line arrives joined, at the start of the snippet.
    {"title": "Drew Pinta - Data at Ramp | LinkedIn", "link": "https://www.linkedin.com/in/drew-pinta",
     "snippet": "New York, New York, United States · Director, Growth Data Science · Ramp"},
    # No profile line at all: the headline has to carry it.
    {"title": "Ryan Delgado – Senior Director of Engineering at Ramp", "link": "https://www.linkedin.com/in/ryantime/",
     "snippet": "Experience: Ramp · Education: University of North Carolina"},
    # Works somewhere else now.
    {"title": "Jinsub Hong - Product Manager @ Kalshi | Angel", "link": "https://www.linkedin.com/in/jinsub",
     "snippet": "Ramp. Apr 2024 - Jan 2026.",
     "rich_snippet": {"top": {"extensions": ["New York, New York, United States", "Product Manager", "Kalshi"]}}},
    # Never worked there: matched on the title alone.
    {"title": "Ruben Kogel - Head of Data at Nourish", "link": "https://www.linkedin.com/in/ruben",
     "snippet": "I build high-performing data science teams."},
    # Surname hidden, so no address could ever be looked up.
    {"title": "Megha P. - Recruiting at Ramp", "link": "https://www.linkedin.com/in/megha-p",
     "snippet": "Recruiting at Ramp"},
    # Not a profile page.
    {"title": "Ramp hiring Data Scientist in New York", "link": "https://www.linkedin.com/jobs/view/123",
     "snippet": "Ramp is hiring."},
]
RECRUITER_RESULTS = [
    {"title": "Daniel Hernandez, M.A. - Talent Acquisition @ Ramp", "link": "https://www.linkedin.com/in/dhernandez",
     "snippet": "New York City Metropolitan Area · Senior Recruiter, Tech · Ramp"},
]


def test_queries_follow_the_form_that_worked_by_hand():
    queries = build_queries("Ramp", analysis(), limit=3)
    assert queries == [
        '"Ramp" "Head of Data" OR "VP of Data" OR "Director of Data Science" site:linkedin.com/in',
        '"Ramp" "Technical Recruiter" site:linkedin.com/in',
    ]  # "Data" is too generic a team name to be worth a third search
    named_team = build_queries("Databricks", analysis(team="CustomerLake"), limit=3)
    assert named_team[2] == '"Databricks" "CustomerLake" director OR head OR manager OR lead site:linkedin.com/in'
    assert len(build_queries("Databricks", analysis(team="CustomerLake"), limit=1)) == 1


def test_clean_name():
    assert clean_name("Daniel Hernandez, M.A.") == "Daniel Hernandez"
    assert clean_name("Katherine Turner (Martinson)") == "Katherine Turner"
    assert clean_name("Romeo Alexander PhD") == "Romeo Alexander"
    assert clean_name("Megha P.") == ""
    assert clean_name("Ramp") == ""


def test_parse_result_reads_all_three_layouts():
    ian, drew, ryan = (parse_result(item, "Ramp") for item in MANAGER_RESULTS[:3])
    assert (ian.name, ian.title, ian.location) == ("Ian Macomber", "VP, Data", "New York, New York, United States")
    assert ian.linkedin_url == "https://www.linkedin.com/in/ian-macomber"  # tracking parameters removed
    assert ian.found_via == "web_search" and "Head of Data. Ramp." in ian.note
    assert (drew.name, drew.title) == ("Drew Pinta", "Director, Growth Data Science")
    assert (ryan.name, ryan.title, ryan.location) == ("Ryan Delgado", "Senior Director of Engineering", "")
    # The labelled layout names the current employer, which settles who has left.
    labelled = {"title": "Thomas Brown - Data Engineer", "link": "https://www.linkedin.com/in/thomas-brown",
                "snippet": "Data Engineer · Experience: Ramp · Location: San Francisco Bay Area."}
    thomas = parse_result(labelled, "Ramp")
    assert (thomas.title, thomas.location) == ("Data Engineer", "San Francisco Bay Area")
    assert parse_result({**labelled, "snippet": "Experience: Stripe · Location: Remote"}, "Ramp") is None


def test_a_two_part_line_with_a_place_is_not_taken_for_a_title():
    item = {"title": "Veera Patel - Ramp", "link": "https://www.linkedin.com/in/veera",
            "rich_snippet": {"top": {"extensions": ["New York, New York, United States", "Ramp"]}}}
    person = parse_result(item, "Ramp")
    assert (person.title, person.location) == ("", "New York, New York, United States")
    titled = {**item, "rich_snippet": {"top": {"extensions": ["Head of Engineering, New York", "Ramp"]}}}
    assert parse_result(titled, "Ramp").title == "Head of Engineering, New York"


def test_parse_result_drops_people_who_are_not_current_employees():
    assert [parse_result(item, "Ramp") for item in MANAGER_RESULTS[3:]] == [None, None, None, None]


def serp_handler(request: httpx.Request) -> httpx.Response:
    query = request.url.params["q"]
    assert request.url.params["engine"] == "google" and request.url.params["api_key"] == "serp-key"
    if "Technical Recruiter" in query:
        return httpx.Response(200, json={"organic_results": RECRUITER_RESULTS})
    if "Head of Data" in query:
        return httpx.Response(200, json={"organic_results": MANAGER_RESULTS})
    return httpx.Response(200, json={"error": "Google hasn't returned any results for this query."})


def test_find_people_and_usage_counting():
    usage = []
    serp = SerpApi(httpx.Client(transport=httpx.MockTransport(serp_handler)), "serp-key",
                   lambda action, credits: usage.append((action, credits)))
    people = find_people(serp, "Ramp", analysis(team="Nonexistent Team"), max_queries=3)
    assert [p.name for p in people] == ["Ian Macomber", "Drew Pinta", "Ryan Delgado", "Daniel Hernandez"]
    assert usage == [("search", 1), ("search", 1)]  # the empty third search is not counted


class ByTitleRanker:
    def rank_candidates(self, job, analysis, candidates):
        def judge(i, person):
            if "Recruiter" in person.title:
                return RankedCandidate(index=i, role="recruiter", score=80, reason="Recruits for tech.")
            if "Growth Data Science" in person.title:
                return RankedCandidate(index=i, role="hiring_manager", score=92, reason="Leads the named team.")
            return RankedCandidate(index=i, role="hiring_manager", score=60, reason="Senior data leader.")
        return CandidateRanking(ranked=[judge(i, p) for i, p in enumerate(candidates)])


def test_web_search_plus_hunter_with_no_rocketreach():
    finder_calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "serpapi.com":
            return serp_handler(request)
        if request.url.path.endswith("/email-finder"):
            finder_calls.append(dict(request.url.params))
            name = request.url.params["full_name"]
            address = name.lower().replace(" ", ".") + "@ramp.com"
            return httpx.Response(200, headers={"X-Credits-Used": "1"}, json={"data": {
                "email": address, "domain": "ramp.com", "verification": {"status": "valid"}}})
        return httpx.Response(404, text="unexpected")

    db = Database(":memory:")
    job_id, _ = db.upsert_job(JobPosting(source="ashby", source_id="1", company="Ramp", title="Data Scientist",
                                         location="New York, NY (HQ)", description="x"))
    db.save_analysis(job_id, "test-model", analysis(), 80)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    report = find_contacts(db, ContactSettings(), ByTitleRanker(), None, Hunter(client, "hunter-key"),
                           log=lambda _: None, web=SerpApi(client, "serp-key"))

    contacts = {c["name"]: c for c in db.contacts(job_id)}
    assert (report.contacts, report.lookups, report.notes) == (2, 0, [])
    assert set(contacts) == {"Drew Pinta", "Daniel Hernandez"}  # best manager and best recruiter
    drew = contacts["Drew Pinta"]
    assert (drew["email"], drew["email_source"], drew["found_via"], drew["role"]) == \
        ("drew.pinta@ramp.com", "hunter", "web_search", "hiring_manager")
    assert drew["linkedin_url"] == "https://www.linkedin.com/in/drew-pinta"
    # No domain is known for this posting, so Hunter is asked by company name.
    assert finder_calls[0] == {"full_name": "Drew Pinta", "company": "Ramp"}
    assert db.job(job_id)["status"] == "contacts_found"
