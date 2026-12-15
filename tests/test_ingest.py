from datetime import datetime, timezone

import httpx

from job_hunter.config import Config
from job_hunter.db import Database
from job_hunter.ingest import ingest, passes_filters
from job_hunter.models import JobPosting


def posting(**overrides) -> JobPosting:
    base = dict(source="test", source_id="1", company="Acme", title="Senior Data Scientist",
                location="New York, NY", description="text")
    return JobPosting(**{**base, **overrides})


def test_filters():
    config = Config.model_validate({"filters": {
        "title_include": ["data scientist"], "title_exclude": ["intern"],
        "location_include": ["US", "Remote", "NY"], "max_age_days": 30,
    }})
    today = datetime(2026, 12, 14, tzinfo=timezone.utc)
    keep = lambda **kw: passes_filters(posting(**kw), config.filters, today)

    assert keep()
    assert not keep(title="Data Engineer")
    assert not keep(title="Data Scientist Intern")
    assert not keep(location="London, UK")
    assert keep(location="London, UK", country="US")  # a structured country field counts
    assert keep(location="Lisbon", remote=True)
    abroad = Config.model_validate({"filters": {"location_include": ["Remote"], "location_exclude": ["France", "EMEA"]}})
    assert passes_filters(posting(location="Remote - California"), abroad.filters, today)
    assert not passes_filters(posting(location="Remote - France"), abroad.filters, today)
    assert not passes_filters(posting(location="Paris", country="France", remote=True), abroad.filters, today)
    assert keep(posted_at=datetime(2026, 12, 1, tzinfo=timezone.utc))
    assert not keep(posted_at=datetime(2026, 10, 1, tzinfo=timezone.utc))
    assert keep(posted_at=None)  # unknown age is kept
    # Company boards list only open roles, so their age is not held against them.
    old_but_open = posting(posted_at=datetime(2026, 6, 3, tzinfo=timezone.utc))
    assert passes_filters(old_but_open, config.filters, today, check_age=False)


GREENHOUSE = {"jobs": [
    {"id": 1, "title": "Senior Data Scientist", "location": {"name": "New York, NY"},
     "absolute_url": "https://boards.greenhouse.io/acme/jobs/1", "company_name": "Acme", "content": "Model things."},
    {"id": 2, "title": "Account Executive", "location": {"name": "New York, NY"},
     "absolute_url": "https://boards.greenhouse.io/acme/jobs/2", "company_name": "Acme", "content": "Sell things."},
]}

JSEARCH = {"data": [
    # The same Acme role, seen again through the aggregator.
    {"job_id": "g1", "job_title": "Senior Data Scientist", "employer_name": "Acme, Inc.",
     "job_city": "New York", "job_state": "NY", "job_apply_link": "https://boards.greenhouse.io/acme/jobs/1",
     "job_description": "Model things, via aggregator.", "employer_website": "https://acme.com"},
    # A new company whose apply link reveals its Lever board.
    {"job_id": "g2", "job_title": "Data Scientist", "employer_name": "NewCo", "job_city": "Austin", "job_state": "TX",
     "job_apply_link": "https://www.linkedin.com/jobs/view/9",
     "apply_options": [{"apply_link": "https://jobs.lever.co/newco/9/apply"}], "job_description": "Science."},
    # Filtered out by title, so its board must not be added.
    {"job_id": "g3", "job_title": "Sales Lead", "employer_name": "OtherCo", "job_city": "Austin", "job_state": "TX",
     "job_apply_link": "https://jobs.ashbyhq.com/otherco/3", "job_description": "Sell."},
]}


def handler(request: httpx.Request) -> httpx.Response:
    if request.url.host == "boards-api.greenhouse.io":
        return httpx.Response(200, json=GREENHOUSE) if "/acme/" in request.url.path else httpx.Response(404, text="nope")
    if request.url.host == "jsearch.p.rapidapi.com":
        return httpx.Response(200, json=JSEARCH)
    return httpx.Response(404, text="nope")


def test_ingest_filters_dedupes_and_discovers_boards():
    config = Config.model_validate({
        "searches": [{"keywords": "data scientist", "location": "United States"}],
        "filters": {"title_include": ["data scientist"]},
        "watchlist": [{"ats": "greenhouse", "slug": "acme"}, {"ats": "greenhouse", "slug": "gone"}],
        "sources": {"jsearch": {"enabled": True}},
    })
    db = Database(":memory:")
    client = httpx.Client(transport=httpx.MockTransport(handler))
    report = ingest(db, config, client, {"RAPIDAPI_KEY": "k"}, log=lambda _: None, pause=0)

    assert report.fetched == 5  # 2 from the board, 3 from the aggregator
    assert report.kept == 3  # the two sightings of the Acme role, plus NewCo
    assert report.new == 2  # the Acme role is stored once
    assert report.boards_discovered == 1
    assert len(report.errors) == 1 and "greenhouse/gone" in report.errors[0]

    jobs = db.list_jobs()
    assert sorted(j["company"] for j in jobs) == ["Acme", "NewCo"]
    acme = next(j for j in jobs if j["company"] == "Acme")
    assert set(acme["sources"].split(",")) == {"greenhouse", "jsearch"}
    assert acme["description"] == "Model things."  # the first description is kept
    assert acme["company_domain"] == "acme.com"  # filled in by the second source

    boards = {(c["ats"], c["slug"], c["origin"]) for c in db.companies()}
    assert ("lever", "newco", "discovered") in boards
    assert not any(slug == "otherco" for _, slug, _ in boards)
    gone = next(c for c in db.companies() if c["slug"] == "gone")
    assert "404" in gone["last_error"]

    # A second run finds nothing new.
    again = ingest(db, config, client, {"RAPIDAPI_KEY": "k"}, log=lambda _: None, pause=0)
    assert again.new == 0 and again.boards_discovered == 0


def test_enabled_source_without_key_is_reported_not_fatal():
    config = Config.model_validate({"sources": {"ats": {"enabled": False}, "jsearch": {"enabled": True},
                                                "apify_linkedin": {"enabled": True}},
                                    "searches": [{"keywords": "x"}]})
    report = ingest(Database(":memory:"), config, httpx.Client(transport=httpx.MockTransport(handler)), {},
                    log=lambda _: None, pause=0)
    assert report.fetched == 0
    assert report.errors == ["jsearch: RAPIDAPI_KEY is not set", "apify_linkedin: APIFY_TOKEN is not set"]
