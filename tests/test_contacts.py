"""Phase 2 end to end, with RocketReach and Hunter replaced by canned HTTP responses."""

import json

import httpx
import pytest

from job_hunter.config import ContactSettings
from job_hunter.contacts import contact_order, find_contacts
from job_hunter.db import Database
from job_hunter.hunter import Hunter
from job_hunter.models import CandidateRanking, JobAnalysis, JobPosting, NamedContact, RankedCandidate
from job_hunter.rocketreach import RocketReach, work_email

MANAGERS = [
    {"id": 1, "name": "Dana Lee", "current_title": "Director of Data Science", "current_employer": "Acme",
     "current_employer_domain": "acme.com", "location": "New York, NY", "linkedin_url": "https://linkedin.com/in/dana"},
    {"id": 2, "name": "Sam Roe", "current_title": "Data Science Manager", "current_employer": "Acme",
     "current_employer_domain": "acme.com"},
]
RECRUITERS = [
    {"id": 3, "name": "Riley Kim", "current_title": "Technical Recruiter", "current_employer": "Acme"},
]
RILEY_PROFILE = {
    "id": 3, "status": "complete", "name": "Riley Kim",
    "recommended_professional_email": "Riley.Kim@acme.com",
    "recommended_personal_email": "riley@gmail.com",
    "emails": [
        {"email": "riley@gmail.com", "type": "personal", "smtp_valid": "valid"},
        {"email": "riley.kim@acme.com", "type": "professional", "smtp_valid": "accept-all"},
    ],
}


class World:
    """Canned behaviour for both services, plus a record of what was asked."""

    def __init__(self, finder=None, verifier=None, claimed=()):
        self.finder = finder or {}  # full name -> (address, verification status) or None
        self.verifier = verifier or {}  # address -> status
        self.claimed = set(claimed)
        self.calls: list[tuple[str, str]] = []
        self.searches: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        self.calls.append((host.split(".")[1], path.rsplit("/", 1)[-1]))
        if host == "api.rocketreach.co":
            assert request.headers["Api-Key"] == "rr-key"
            if path.endswith("/person/search"):
                query = json.loads(request.content)["query"]
                self.searches.append(query)
                if "Director of Data Science" in query["current_title"]:
                    return httpx.Response(201, json=MANAGERS)  # documented shape: a bare list
                return httpx.Response(201, json={"profiles": RECRUITERS})  # shape shown in the guides
            if path.endswith("/person/lookup"):
                return httpx.Response(200, json={"id": 3, "status": "searching", "name": "Riley Kim"})
            if path.endswith("/person/checkStatus"):
                return httpx.Response(200, json=[RILEY_PROFILE])
        if host == "api.hunter.io":
            assert request.headers["X-API-KEY"] == "hunter-key"
            if path.endswith("/email-finder"):
                name = request.url.params["full_name"]
                if name in self.claimed:
                    return httpx.Response(451, json={"errors": [{"id": "claimed_email", "code": 451}]})
                found = self.finder.get(name)
                if not found:
                    return httpx.Response(200, json={"data": {"email": None, "score": None}})
                return httpx.Response(200, headers={"X-Credits-Used": "1"}, json={"data": {
                    "email": found[0], "score": 95, "domain": "acme.com", "verification": {"status": found[1]},
                }})
            if path.endswith("/email-verifier"):
                status = self.verifier.get(request.url.params["email"], "unknown")
                return httpx.Response(200, headers={"X-Credits-Used": "0.5"}, json={"data": {"status": status}})
            if path.endswith("/domain-search"):
                return httpx.Response(200, headers={"X-Credits-Used": "2"}, json={"data": {"emails": [
                    {"value": "dana.lee@acme.com", "first_name": "Dana", "last_name": "Lee",
                     "position": "Director of Data Science", "verification": {"status": "valid"}},
                    {"value": "sam.roe@acme.com", "first_name": "Sam", "last_name": "Roe",
                     "position": "Data Science Manager", "verification": {"status": None}},
                    {"value": "info@acme.com", "first_name": None, "last_name": None},
                ]}})
        return httpx.Response(404, text="unexpected request")


class FixedRanker:
    """Ranks by name, so tests do not need a model."""

    SCORES = {"Dana Lee": ("hiring_manager", 90), "Riley Kim": ("recruiter", 80), "Sam Roe": ("hiring_manager", 70),
              "Pat Named": ("recruiter", 95)}

    def rank_candidates(self, job, analysis, candidates):
        ranked = [
            RankedCandidate(index=i, role=self.SCORES[c.name][0], score=self.SCORES[c.name][1], reason="test")
            for i, c in enumerate(candidates)
        ]
        return CandidateRanking(ranked=ranked)


def setup(world: World, named=(), settings=None, use_rocketreach=True, usage=None):
    db = Database(":memory:")
    job_id, _ = db.upsert_job(JobPosting(source="test", source_id="1", company="Acme",
                                         title="Senior Data Scientist", location="New York, NY", description="x"))
    db.save_analysis(job_id, "test-model", JobAnalysis(
        summary="Builds models.", responsibilities=[], must_haves=[], nice_to_haves=[], seniority="senior",
        team="Growth", reports_to="", hiring_manager_titles=["Director of Data Science", "Data Science Manager"],
        recruiter_titles=["Technical Recruiter"], named_contacts=list(named),
    ), 80)
    client = httpx.Client(transport=httpx.MockTransport(world))
    usage = usage if usage is not None else []
    rocketreach = RocketReach(client, "rr-key", lambda a, c: usage.append(("rocketreach", a, c)), poll_delay=0) \
        if use_rocketreach else None
    hunter = Hunter(client, "hunter-key", lambda a, c: usage.append(("hunter", a, c)), poll_delay=0)
    settings = settings or ContactSettings()
    report = find_contacts(db, settings, FixedRanker(), rocketreach, hunter, log=lambda _: None)
    contacts = {c["name"]: c for c in db.contacts(job_id)}
    return db, job_id, report, contacts


def test_hunter_first_then_one_rocketreach_lookup():
    world = World(finder={"Dana Lee": ("dana.lee@acme.com", "valid")}, verifier={"riley.kim@acme.com": "valid"})
    usage = []
    db, job_id, report, contacts = setup(world, usage=usage)

    assert (report.jobs, report.contacts, report.lookups) == (1, 2, 1)
    assert set(contacts) == {"Dana Lee", "Riley Kim"}  # two usable people, so Sam was never looked up
    dana, riley = contacts["Dana Lee"], contacts["Riley Kim"]
    assert (dana["email"], dana["email_status"], dana["email_source"], dana["role"]) == \
        ("dana.lee@acme.com", "valid", "hunter", "hiring_manager")
    # Riley: Hunter had nothing, RocketReach supplied the work address, Hunter verified it.
    assert (riley["email"], riley["email_status"], riley["email_source"]) == ("riley.kim@acme.com", "valid", "rocketreach")
    assert not any("gmail" in c["email"] for c in contacts.values())  # personal addresses are never used

    job = db.job(job_id)
    assert job["status"] == "contacts_found"
    assert job["company_domain"] == "acme.com"  # learned from the RocketReach profiles
    # With no domain known up front, the search names the employer exactly.
    assert world.searches[0] == {"current_title": ["Director of Data Science", "Data Science Manager"],
                                 "current_employer": ['"Acme"']}
    assert ("rocketreach", "checkStatus") in world.calls  # the lookup was polled until complete
    assert ("rocketreach", "lookup", 1) in usage and ("hunter", "email_finder", 1.0) in usage


def test_lookup_cap_and_invalid_addresses():
    # Hunter knows Dana and Sam; nothing for Riley, and the cap forbids a paid lookup.
    world = World(finder={"Dana Lee": ("dana.lee@acme.com", "valid"), "Sam Roe": ("sam.roe@acme.com", "")},
                  verifier={"sam.roe@acme.com": "invalid"})
    db, job_id, report, contacts = setup(world, settings=ContactSettings(max_rocketreach_lookups_per_run=0))

    assert (report.contacts, report.lookups) == (1, 0)
    assert "Riley Kim" not in contacts
    assert contacts["Sam Roe"]["email_status"] == "invalid"  # recorded, but not counted as usable
    assert ("rocketreach", "lookup") not in world.calls
    assert any("cap of 0" in note for note in report.notes)


def test_accept_all_addresses_follow_the_setting():
    world = World(finder={"Dana Lee": ("dana.lee@acme.com", "accept_all")}, verifier={"dana.lee@acme.com": "accept_all"})
    strict = ContactSettings(max_rocketreach_lookups_per_run=0)
    _, _, report, _ = setup(world, settings=strict)
    assert report.contacts == 0

    lenient = ContactSettings(max_rocketreach_lookups_per_run=0, allow_accept_all=True)
    db, job_id, report, _ = setup(world, settings=lenient)
    assert report.contacts == 1


def test_person_who_opted_out_is_flagged_and_skipped():
    world = World(finder={"Sam Roe": ("sam.roe@acme.com", "valid")}, claimed={"Dana Lee"})
    db, job_id, report, contacts = setup(world, settings=ContactSettings(max_rocketreach_lookups_per_run=0))
    assert contacts["Dana Lee"]["do_not_contact"] == 1 and contacts["Dana Lee"]["email"] == ""
    assert contacts["Sam Roe"]["email"] == "sam.roe@acme.com"
    assert report.contacts == 1


def test_contact_named_in_the_posting_is_used_and_verified():
    world = World(verifier={"pat@acme.com": "valid"})
    named = [NamedContact(name="Pat Named", title="Recruiter", email="pat@acme.com")]
    _, _, report, contacts = setup(world, named=named, settings=ContactSettings(per_job=1))
    assert report.contacts == 1
    assert (contacts["Pat Named"]["email"], contacts["Pat Named"]["email_source"]) == ("pat@acme.com", "posting")
    assert ("hunter", "email-finder") not in world.calls  # the address was already known


def test_hunter_alone_when_rocketreach_is_not_configured():
    world = World(verifier={"sam.roe@acme.com": "valid"})
    _, _, report, contacts = setup(world, use_rocketreach=False)
    assert report.contacts == 2 and report.lookups == 0
    assert contacts["Dana Lee"]["email_source"] == "hunter"
    assert contacts["Sam Roe"]["email_status"] == "valid"  # unverified by the search, so verified separately
    assert not any(host == "rocketreach" for host, _ in world.calls)


def test_no_services_is_an_error():
    with pytest.raises(ValueError):
        find_contacts(Database(":memory:"), ContactSettings(), FixedRanker(), None, None)


def test_contact_order_puts_one_of_each_role_first():
    ranking = CandidateRanking(ranked=[
        RankedCandidate(index=0, role="hiring_manager", score=90, reason=""),
        RankedCandidate(index=1, role="hiring_manager", score=85, reason=""),
        RankedCandidate(index=2, role="recruiter", score=60, reason=""),
        RankedCandidate(index=3, role="recruiter", score=40, reason=""),  # below the bar
        RankedCandidate(index=4, role="other", score=99, reason=""),  # not involved in hiring
    ])
    assert [r.index for r in contact_order(ranking)] == [0, 2, 1]


def test_work_email_never_returns_a_personal_address():
    assert work_email(RILEY_PROFILE) == ("riley.kim@acme.com", "accept_all")
    assert work_email({"emails": [{"email": "me@gmail.com", "type": "personal", "smtp_valid": "valid"}],
                       "recommended_personal_email": "me@gmail.com"}) is None
    assert work_email({"emails": [{"email": "old@acme.com", "type": "professional", "smtp_valid": "invalid"}],
                       "current_work_email": "old@acme.com"}) is None
    assert work_email({"emails": [
        {"email": "a@acme.com", "type": "professional", "smtp_valid": "unknown"},
        {"email": "b@acme.com", "type": "professional", "smtp_valid": "valid"},
    ]}) == ("b@acme.com", "valid")
