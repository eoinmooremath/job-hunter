"""Source parsers, run against responses shaped like the real feeds."""

import json

import httpx

from job_hunter.config import ApifyLinkedInSettings, JSearchSettings, Search
from job_hunter.sources import apify_linkedin, ats, jsearch

GREENHOUSE = {
    "jobs": [{
        "id": 8805655002,
        "title": "Senior Data Scientist",
        "location": {"name": "San Francisco, CA"},
        "absolute_url": "https://databricks.com/company/careers/open-positions/job?gh_jid=8805655002",
        "company_name": "Databricks",
        "first_published": "2026-09-16T09:11:57-04:00",
        "updated_at": "2026-12-04T04:21:30-05:00",
        "content": "&lt;p&gt;Build models.&lt;/p&gt;&lt;ul&gt;&lt;li&gt;5+ years of Python&lt;/li&gt;"
                   "&lt;li&gt;SQL &amp;amp; Spark&lt;/li&gt;&lt;/ul&gt;",
        "departments": [{"id": 1, "name": "Data Science"}],
    }],
    "meta": {"total": 1},
}

LEVER = [{
    "id": "abc",
    "text": "Machine Learning Engineer",
    "categories": {"location": "New York, NY", "team": "ML Platform", "commitment": "Full-time"},
    "country": "US",
    "workplaceType": "hybrid",
    "createdAt": 1786469891368,
    "descriptionPlain": "About the role",
    "lists": [{"text": "What you'll do", "content": "<li>Ship models</li><li>Own pipelines</li>"}],
    "additionalPlain": "Benefits apply.",
    "hostedUrl": "https://jobs.lever.co/acme/abc",
    "applyUrl": "https://jobs.lever.co/acme/abc/apply",
}]

ASHBY = {
    "apiVersion": "1",
    "jobs": [
        {
            "id": "x1", "title": " Software Engineer, Security", "department": "Engineering", "team": "Backend",
            "location": "New York, NY (HQ)", "isRemote": True, "isListed": True,
            "publishedAt": "2026-04-07T17:12:35.753+00:00",
            "jobUrl": "https://jobs.ashbyhq.com/ramp/x1", "applyUrl": "https://jobs.ashbyhq.com/ramp/x1/application",
            "descriptionPlain": "ABOUT RAMP",
            "address": {"postalAddress": {"addressCountry": "USA"}},
        },
        {"id": "x2", "title": "Unlisted role", "isListed": False},
    ],
}


def client_returning(payload, status=200, seen=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, json=payload)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_greenhouse():
    seen = []
    [job] = ats.fetch_greenhouse(client_returning(GREENHOUSE, seen=seen), "databricks")
    assert str(seen[0].url) == "https://boards-api.greenhouse.io/v1/boards/databricks/jobs?content=true"
    assert (job.company, job.title, job.location) == ("Databricks", "Senior Data Scientist", "San Francisco, CA")
    assert job.source_id == "databricks:8805655002"
    assert job.description == "Build models.\n- 5+ years of Python\n- SQL & Spark"
    assert job.team == "Data Science"
    assert job.company_domain == "databricks.com"  # the posting is hosted on the company's own site
    assert job.posted_at.isoformat() == "2026-09-16T09:11:57-04:00"


def test_lever():
    [job] = ats.fetch_lever(client_returning(LEVER), "acme", "Acme")
    assert (job.company, job.title, job.country) == ("Acme", "Machine Learning Engineer", "US")
    assert job.description == "About the role\n\nWhat you'll do\n- Ship models\n- Own pipelines\n\nBenefits apply."
    assert job.remote is False
    assert job.team == "ML Platform"
    assert job.company_domain == ""  # hosted on lever.co, which says nothing about the company's domain
    assert job.posted_at.year == 2026


def test_ashby_skips_unlisted_roles():
    [job] = ats.fetch_ashby(client_returning(ASHBY), "ramp", "Ramp")
    assert job.title == "Software Engineer, Security"
    assert (job.country, job.remote, job.team) == ("USA", True, "Backend")
    assert job.apply_url.endswith("/application")


def test_board_from_url():
    assert ats.board_from_url("https://boards.greenhouse.io/stripe/jobs/123") == ("greenhouse", "stripe")
    assert ats.board_from_url("https://job-boards.greenhouse.io/Anthropic/jobs/4") == ("greenhouse", "anthropic")
    assert ats.board_from_url("https://boards.greenhouse.io/embed/job_app?token=1&for=acme") == ("greenhouse", "acme")
    assert ats.board_from_url("https://jobs.lever.co/palantir/6ed7/apply") == ("lever", "palantir")
    assert ats.board_from_url("https://jobs.ashbyhq.com/ramp/344/application") == ("ashby", "ramp")
    assert ats.board_from_url("https://www.linkedin.com/jobs/view/1") is None
    assert ats.board_from_url("https://databricks.com/careers?gh_jid=1") is None
    assert ats.board_from_url("") is None


def test_jsearch_request_and_parsing():
    payload = {"status": "OK", "data": [
        {
            "job_id": "j1", "job_title": "Data Scientist", "employer_name": "NewCo",
            "employer_website": "https://www.newco.com", "job_city": "Austin", "job_state": "TX",
            "job_country": "US", "job_is_remote": False,
            "job_apply_link": "https://www.linkedin.com/jobs/view/1",
            "apply_options": [{"publisher": "Lever", "apply_link": "https://jobs.lever.co/newco/1"}],
            "job_description": "Do data science.", "job_posted_at_datetime_utc": "2026-12-10T00:00:00.000Z",
        },
        {"job_id": "j2", "job_title": "", "employer_name": "Nameless"},  # unusable, dropped
    ]}
    seen = []
    jobs = jsearch.search(client_returning(payload, seen=seen), "rapid-key",
                          Search(keywords="data scientist", location="Texas"), JSearchSettings(enabled=True))
    request = seen[0]
    assert request.url.host == "jsearch.p.rapidapi.com" and request.url.path == "/search"
    assert request.url.params["query"] == "data scientist in Texas"
    assert request.headers["X-RapidAPI-Key"] == "rapid-key"
    [job] = jobs
    assert (job.company, job.location, job.company_domain) == ("NewCo", "Austin, TX", "newco.com")
    assert job.apply_links == ["https://www.linkedin.com/jobs/view/1", "https://jobs.lever.co/newco/1"]
    assert job.posted_at.isoformat() == "2026-12-10T00:00:00+00:00"


def test_apify_linkedin_request_and_parsing():
    item = {
        "jobId": "4476983365", "title": "Software Engineer II (Java/AWS)", "company": "JPMorganChase",
        "companyUrl": "https://www.linkedin.com/company/jpmorganchase", "location": "New York, NY",
        "url": "https://www.linkedin.com/jobs/view/4476983365", "postedDate": "2026-10-29",
        "descriptionText": "Job Description\n\nYou're ready.",
    }
    seen = []
    polls = iter(["RUNNING", "SUCCEEDED"])

    def handler(request):
        seen.append(request)
        if request.method == "POST":
            return httpx.Response(201, json={"data": {"id": "run1", "status": "READY"}})
        if request.url.path == "/v2/actor-runs/run1":
            return httpx.Response(200, json={"data": {"id": "run1", "status": next(polls)}})
        return httpx.Response(200, json=[item])

    jobs = apify_linkedin.search(
        httpx.Client(transport=httpx.MockTransport(handler)), "apify-token",
        [Search(keywords="software engineer", location="United States"),
         Search(keywords="data analyst", location="United States")],
        ApifyLinkedInSettings(enabled=True, max_jobs_per_search=5), sleep=lambda _: None,
    )
    # Both keywords share a location, so one run: start it, check twice, fetch the items.
    assert [(r.method, r.url.path) for r in seen] == [
        ("POST", "/v2/acts/sones~linkedin-jobs-scraper-lowcost/runs"),
        ("GET", "/v2/actor-runs/run1"), ("GET", "/v2/actor-runs/run1"),
        ("GET", "/v2/actor-runs/run1/dataset/items"),
    ]
    request = seen[0]
    assert request.headers["Authorization"] == "Bearer apify-token"
    body = json.loads(request.content)
    assert body["keywords"] == ["software engineer", "data analyst"]
    assert (body["location"], body["maxJobsPerSearch"], body["postedWithin"]) == ("United States", 5, "week")
    [job] = jobs
    assert (job.source_id, job.company, job.title) == ("4476983365", "JPMorganChase", "Software Engineer II (Java/AWS)")
    assert job.description.startswith("Job Description")
    assert job.posted_at.date().isoformat() == "2026-10-29"


def test_apify_failed_or_slow_runs_raise_without_starting_another():
    import pytest

    from job_hunter.http import ApiError

    starts = []

    def handler(status):
        def respond(request):
            if request.method == "POST":
                starts.append(1)
                return httpx.Response(201, json={"data": {"id": "r", "status": "READY"}})
            return httpx.Response(200, json={"data": {"id": "r", "status": status}})
        return respond

    args = ([Search(keywords="x", location="US")], ApifyLinkedInSettings(enabled=True))
    with pytest.raises(ApiError, match="ended FAILED"):
        apify_linkedin.search(httpx.Client(transport=httpx.MockTransport(handler("FAILED"))), "t", *args,
                              sleep=lambda _: None)
    with pytest.raises(ApiError, match="still RUNNING"):
        apify_linkedin.search(httpx.Client(transport=httpx.MockTransport(handler("RUNNING"))), "t", *args,
                              max_wait=120, sleep=lambda _: None)
    assert starts == [1, 1]  # one start per search, never a second one


def test_apify_remote_searches_run_separately_and_mark_their_jobs_remote():
    bodies = []
    item = {"jobId": "1", "title": "AI Engineer", "company": "Acme", "location": "McLean, VA", "url": "u"}

    def handler(request):
        if request.method == "POST":
            bodies.append(json.loads(request.content))
            return httpx.Response(201, json={"data": {"id": f"r{len(bodies)}", "status": "SUCCEEDED"}})
        return httpx.Response(200, json=[item])

    jobs = apify_linkedin.search(
        httpx.Client(transport=httpx.MockTransport(handler)), "t",
        [Search(keywords="AI engineer", location="Los Angeles, CA"),
         Search(keywords="AI engineer", location="United States", workplace_types=["remote"]),
         Search(keywords="AI architect", location="United States", workplace_types=["remote"])],
        ApifyLinkedInSettings(enabled=True), sleep=lambda _: None,
    )
    assert [(b["location"], b.get("workplaceTypes"), b["keywords"]) for b in bodies] == [
        ("Los Angeles, CA", None, ["AI engineer"]),
        ("United States", ["remote"], ["AI engineer", "AI architect"]),
    ]
    assert [(j.location, j.remote) for j in jobs] == [("McLean, VA", None), ("McLean, VA (Remote)", True)]


WELLFOUND_ITEMS = [
    {"id": 5243239, "title": "AI Engineer", "companyName": "LandOffer", "remote": True,
     "acceptedRemoteLocations": ["United States"], "locationNames": ["Los Angeles"],
     "jobAddressCountry": "United States", "companyWebsite": "https://www.landoffer.ai",
     "portalUrl": "https://wellfound.com/jobs/5243239-ai-engineer", "postedAt": "2026-12-07T11:52:17.000Z",
     "description": "Build LLM agents for real estate."},
    {"id": 5314671, "title": "AI Engineer", "companyName": "Holy Algorithm", "remote": True,
     "acceptedRemoteLocations": ["Portugal"], "portalUrl": "https://wellfound.com/jobs/5314671-ai-engineer",
     "description": "Remote from Portugal only."},
    {"id": 1, "title": "Applied AI Engineer", "companyName": "Onsite Co", "remote": False,
     "locationNames": ["Los Angeles", "San Francisco"], "companyWebsite": "onsite.co",
     "description": {"text": "Plain text.", "html": "<p>Plain text.</p>"}},
]


def test_wellfound_runs_per_phrase_and_keeps_only_us_remote_jobs():
    from job_hunter.config import WellfoundSettings
    from job_hunter.sources import apify_wellfound

    bodies = []

    def handler(request):
        if request.method == "POST":
            bodies.append(json.loads(request.content))
            return httpx.Response(201, json={"data": {"id": f"r{len(bodies)}", "status": "SUCCEEDED"}})
        return httpx.Response(200, json=WELLFOUND_ITEMS if request.url.path.endswith("r1/dataset/items") else [])

    jobs = apify_wellfound.search(
        httpx.Client(transport=httpx.MockTransport(handler)), "t",
        [Search(keywords="AI engineer", location="Los Angeles, CA"), Search(keywords="AI engineer", location="US")],
        WellfoundSettings(enabled=True, locations=["los-angeles"], max_results_per_search=20), sleep=lambda _: None,
    )
    # One phrase (repeated searches collapse): a remote run and a Los Angeles run.
    assert [(b["query"], b.get("remote"), b.get("location"), b["maxResults"]) for b in bodies] == [
        ("AI engineer", True, None, 20), ("AI engineer", None, ["los-angeles"], 20)]
    assert all(b["enrichDetail"] and b["descriptionFormat"] == "text" for b in bodies)
    assert [(j.company, j.location, j.remote, j.company_domain) for j in jobs] == [
        ("LandOffer", "Remote (United States)", True, "landoffer.ai"),  # the Portugal-only job is dropped
        ("Onsite Co", "Los Angeles, San Francisco", False, "onsite.co"),
    ]
    landoffer = jobs[0]
    assert (landoffer.source, landoffer.source_id, landoffer.posted_at.date().isoformat()) == (
        "wellfound", "5243239", "2026-12-07")
    assert jobs[1].description == "Plain text."


def test_apify_start_is_retried_only_when_the_connection_never_opened():
    import pytest

    from job_hunter.http import ApiError

    attempts = []

    def flaky(request):
        attempts.append(request.method)
        if len(attempts) == 1:
            raise httpx.ConnectError("connection reset during handshake")
        if request.method == "POST":
            return httpx.Response(201, json={"data": {"id": "r", "status": "SUCCEEDED"}})
        return httpx.Response(200, json=[])

    args = ([Search(keywords="x", location="US")], ApifyLinkedInSettings(enabled=True))
    assert apify_linkedin.search(httpx.Client(transport=httpx.MockTransport(flaky)), "t", *args,
                                 sleep=lambda _: None) == []
    assert attempts == ["POST", "POST", "GET"]

    def read_timeout(request):
        raise httpx.ReadTimeout("no answer")

    with pytest.raises(ApiError, match="a run may have started"):
        apify_linkedin.search(httpx.Client(transport=httpx.MockTransport(read_timeout)), "t", *args,
                              sleep=lambda _: None)
