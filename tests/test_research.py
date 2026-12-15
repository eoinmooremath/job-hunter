"""Automated lead research with canned HTTP responses and a stand-in model. Every person is made up."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from job_hunter import leads, research
from job_hunter.llm import LLMError

PROFILE_URL = "https://www.linkedin.com/in/janedoe-example"

PROFILE = {
    "publicIdentifier": "janedoe-example", "firstName": "Jane", "lastName": "Doe",
    "headline": "Engineering at Example Corp", "about": "Hiring engineers for the applied AI team.",
    "photo": "https://media.example.com/photo.jpg", "connectionsCount": 500, "hiring": True,
    "location": {"linkedinText": "Brooklyn, New York, United States",
                 "parsed": {"city": "Brooklyn", "state": "New York", "country": "United States"}},
    "experience": [
        {"position": "Head of Applied AI", "companyName": "Example Corp", "startDate": {"text": "Aug 2019"},
         "endDate": {"text": "Present"}, "description": "Runs the model router. Call 212-555-0143."},
        {"position": "Founding Engineer", "companyName": "Widgetly", "startDate": {"text": "Jan 2014"},
         "endDate": {"text": "Jan 2015"}},
    ],
    "education": [{"schoolName": "Example University", "degree": "BS", "fieldOfStudy": "Computer Science"}],
    "volunteering": [{"title": "Board member, a local group"}],
    "moreProfiles": [{"firstName": "Someone", "lastName": "Else"}],
    "skills": [{"name": "Python"}, {"name": "LLMs"}],
}
POSTS = [
    {"type": "post", "linkedinUrl": "https://www.linkedin.com/posts/janedoe-example_router-activity-1",
     "content": "Today we are launching our router. Three years ago we built it to cut model costs.",
     "author": {"publicIdentifier": "janedoe-example", "name": "Jane Doe"}, "postedAt": {"date": "2026-08-19T10:00:00Z"}},
    {"type": "post", "linkedinUrl": "https://www.linkedin.com/posts/ceo-example_raise-activity-2",
     "content": "We raised a round.", "author": {"publicIdentifier": "ceo-example", "name": "Pat Ceo"},
     "postedAt": {"date": "2026-06-01T10:00:00Z"}},
]
GOOGLE = {"organic_results": [
    {"title": "Introducing the router - Example Corp blog", "link": "https://example.com/blog/router",
     "snippet": "Jane Doe, Head of Applied AI at Example Corp, on routing models."},
    {"title": "Jane Doe, dentist", "link": "https://dentists.example.org/jane-doe", "snippet": "Dr. Jane Doe, DDS."},
    {"title": "Jane Doe phone and address", "link": "https://www.spokeo.com/Jane-Doe", "snippet": "Jane Doe Example Corp"},
    {"title": "Jane Doe - LinkedIn", "link": PROFILE_URL, "snippet": "Jane Doe Example Corp"},
]}
YOUTUBE = {"video_results": [
    {"title": "How Example Corp routes models | Jane Doe", "link": "https://www.youtube.com/watch?v=abc",
     "description": "A talk.", "channel": {"name": "AI Conf"}, "published_date": "3 months ago"},
]}
HOME_HTML = ('<html><head><title>Example Corp | Spend management</title>'
             '<meta name="description" content="Cards, bill pay and accounting for finance teams."></head>'
             '<body><nav>menu</nav><h1>Save time and money</h1><script>x()</script></body></html>')
NEWS_RSS = """<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>
<item><title>Example Corp launches its model router - TechNews</title><link>https://news.google.com/rss/articles/a1</link>
<pubDate>Thu, 20 Aug 2026 13:00:00 GMT</pubDate><description>&lt;a href="x"&gt;Example Corp launches&lt;/a&gt;</description>
<source url="https://technews.example.com">TechNews</source></item>
<item><title>Markets ramp up as Example Corp up 5% - Wire</title><link>https://news.google.com/rss/articles/a2</link>
<pubDate>Thu, 20 Aug 2026 13:00:00 GMT</pubDate><description>x</description><source url="https://wire.example.com">Wire</source></item>
<item><title>Example Corp raises a round - Old News</title><link>https://news.google.com/rss/articles/a3</link>
<pubDate>Mon, 01 Jan 2024 13:00:00 GMT</pubDate><description>x</description><source url="https://old.example.com">Old News</source></item>
<item><title>Example Corp people search - Spokeo</title><link>https://news.google.com/rss/articles/a4</link>
<pubDate>Thu, 20 Aug 2026 13:00:00 GMT</pubDate><description>x</description><source url="https://www.spokeo.com">Spokeo</source></item>
</channel></rss>"""
PERSON_RSS = """<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Example Corp names Jane Doe head of applied AI - BizWire</title><link>https://news.google.com/rss/articles/p1</link>
<pubDate>Tue, 03 Mar 2026 09:00:00 GMT</pubDate><description>Jane Doe joins Example Corp leadership.</description>
<source url="https://bizwire.example.com">BizWire</source></item>
</channel></rss>"""
BLOG_HTML = ("<html><nav>menu</nav><article><h1>Introducing the router</h1><p>By Jane Doe.</p>"
             "<p>The model you choose today could be outdated by Friday. Write to jane@example.com.</p>"
             "</article><script>var x=1</script></html>")


def world(seen: list):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        host, path = request.url.host, request.url.path
        if host == "api.apify.com":
            if request.method == "POST":
                run = "p" if "profile-scraper" in path else "q"
                return httpx.Response(201, json={"data": {"id": run, "status": "SUCCEEDED"}})
            if path.endswith("/dataset/items"):
                return httpx.Response(200, json=[PROFILE] if "/p/" in path else POSTS)
        if host == "serpapi.com":
            return httpx.Response(200, json=YOUTUBE if request.url.params["engine"] == "youtube" else GOOGLE)
        if host == "api.github.com":
            if path == "/search/users":
                return httpx.Response(200, json={"items": [{"login": "janedoe"}, {"login": "jdoe2"}]})
            if path == "/users/janedoe":
                return httpx.Response(200, json={"login": "janedoe", "name": "Jane Doe", "company": "@examplecorp",
                                                 "bio": "Applied AI at Example Corp", "blog": "",
                                                 "html_url": "https://github.com/janedoe"})
            if path == "/users/jdoe2":
                return httpx.Response(200, json={"login": "jdoe2", "name": "Jane Doe", "company": "Acme",
                                                 "html_url": "https://github.com/jdoe2"})
            if path == "/users/janedoe/repos":
                return httpx.Response(200, json=[{"name": "router-evals", "description": "Shadow traffic evals",
                                                  "stargazers_count": 12, "pushed_at": "2026-10-01T00:00:00Z"},
                                                 {"name": "forked", "fork": True}])
        if host == "api.semanticscholar.org":
            return httpx.Response(200, json={"data": [{"authorId": "1", "name": "Jane Doe", "affiliations": [],
                                                       "paperCount": 3, "url": "https://www.semanticscholar.org/author/1"}]})
        if host == "itunes.apple.com":
            return httpx.Response(200, json={"results": [
                {"trackName": "How Example Corp builds with AI", "collectionName": "Eng Podcast",
                 "description": "With Jane Doe, Head of Applied AI at Example Corp.",
                 "trackViewUrl": "https://podcasts.example.com/ep1", "releaseDate": "2026-12-02T00:00:00Z"},
                {"trackName": "Gardening", "description": "With Jane Doe from the garden club.",
                 "trackViewUrl": "https://podcasts.example.com/ep2"},
            ]})
        if host == "example.com":
            return httpx.Response(200, text=BLOG_HTML, headers={"content-type": "text/html"})
        if host == "podcasts.example.com":
            return httpx.Response(404)
        if host in ("example.ai", "example.io"):
            return httpx.Response(404)
        if host == "examplecorp.com":
            return httpx.Response(200, text=HOME_HTML, headers={"content-type": "text/html"})
        if host == "news.google.com":
            person = '"Jane Doe"' in request.url.params["q"]
            return httpx.Response(200, text=PERSON_RSS if person else NEWS_RSS,
                                  headers={"content-type": "application/rss+xml"})
        raise AssertionError(f"unexpected request {request.url}")
    return handler


def card(tmp_path: Path) -> dict:
    data = tmp_path / "data"
    (data / "resumes").mkdir(parents=True, exist_ok=True)
    (data / "resumes" / "ai_engineer.md").write_text(
        "# Me\nLived in Brooklyn. Built a RAG system that answers questions with exact citations. "
        "A fixed set of test questions is rerun after every change.\n", encoding="utf-8")
    return {
        "contact_id": 1, "name": "Jane Doe", "stored_title": "Brooklyn, New York", "role": "hiring_manager",
        "linkedin_url": PROFILE_URL, "why_picked": "runs the team", "do_not_contact": False,
        "company": "Example Corp", "company_domain": "", "same_person_other_jobs": [],
        "job": {"id": 4, "title": "Applied AI Engineer", "team": "Applied AI", "resume": "ai_engineer",
                "url": "https://jobs.example.com/4", "about": "Example Corp builds spend software. We hire builders."},
        "brief_path": "data/leads/1-jane-doe.md", "brief_exists": False,
        "your_material": ["data/resumes/ai_engineer.md"],
    }


def gather(tmp_path: Path, seen: list, usage: list, **settings) -> research.Dossier:
    return research.gather(
        card(tmp_path), httpx.Client(transport=httpx.MockTransport(world(seen))),
        {"APIFY_TOKEN": "apify-token", "SERPAPI_KEY": "serp-key"}, research.ResearchSettings(**settings),
        on_usage=lambda *args: usage.append(args), sleep=lambda _: None, today="2026-12-14",
    )


def test_gather_collects_checks_identity_and_strips_contact_details(tmp_path: Path):
    seen, usage = [], []
    dossier = gather(tmp_path, seen, usage)
    assert dossier.identity == "confirmed"
    # The profile keeps working life only, at city level.
    profile = dossier.profile
    assert profile["city"] == "Brooklyn, United States"
    assert "photo" not in profile and "volunteering" not in profile and "moreProfiles" not in profile
    assert "212-555-0143" not in json.dumps(profile)
    kinds = {i.title: (i.kind, i.sid) for i in dossier.items}
    assert kinds["LinkedIn profile of Jane Doe"] == ("linkedin_profile", "S1")
    by_kind = {}
    for item in dossier.items:
        by_kind.setdefault(item.kind, []).append(item)
    assert len(by_kind["linkedin_post"]) == 1 and len(by_kind["linkedin_repost"]) == 1
    urls = [i.url for i in dossier.items]
    assert not any("spokeo" in u for u in urls)                      # people-search site never kept
    assert urls.count(PROFILE_URL) == 1                              # LinkedIn only through the actor
    dentist = next(i for i in dossier.items if "dentist" in i.title)
    assert (dentist.confirmed, dentist.sid) == (False, "")           # same name, no tie to the company
    blog = next(i for i in dossier.items if i.url == "https://example.com/blog/router")
    assert blog.confirmed and "outdated by Friday" in blog.text      # the page itself was read
    assert "jane@example.com" not in blog.text and "[address removed]" in blog.text
    assert "var x" not in blog.text and "menu" not in blog.text
    assert any(i.kind == "github" and "router-evals" in i.text and "forked" not in i.text for i in dossier.items)
    assert any("jdoe2" in n for n in dossier.notes)                  # same-name GitHub user set aside
    assert any("Semantic Scholar" in n for n in dossier.notes)
    assert any(i.kind == "podcast" and i.confirmed for i in dossier.items)
    assert any("garden club" not in i.text for i in dossier.items if i.kind == "podcast")
    assert any("Could not read https://podcasts.example.com/ep1" in n for n in dossier.notes)
    # One profile, the posts, three Google searches and one YouTube search were billed.
    assert [u[:2] for u in usage] == [("apify", "linkedin_profile"), ("apify", "linkedin_posts")] + \
        [("serpapi", "lead_search")] * 3 + [("serpapi", "lead_youtube")]
    profile_run = next(r for r in seen if r.method == "POST" and "profile-scraper" in r.url.path)
    assert json.loads(profile_run.content) == {"profileScraperMode": research.PROFILE_MODE, "urls": [PROFILE_URL]}
    posts_run = next(r for r in seen if r.method == "POST" and "profile-posts" in r.url.path)
    assert json.loads(posts_run.content)["scrapeComments"] is False


def test_gather_without_keys_still_uses_the_free_sources(tmp_path: Path):
    seen = []
    dossier = research.gather(card(tmp_path), httpx.Client(transport=httpx.MockTransport(world(seen))), {},
                              research.ResearchSettings(), sleep=lambda _: None)
    assert not any(r.url.host in ("api.apify.com", "serpapi.com") for r in seen)
    assert any("APIFY_TOKEN is not set" in n for n in dossier.notes)
    assert any("SERPAPI_KEY is not set" in n for n in dossier.notes)
    assert dossier.identity == "unconfirmed"


def test_dossier_round_trips_through_json(tmp_path: Path):
    dossier = gather(tmp_path, [], [])
    again = research.Dossier.from_json(dossier.to_json())
    assert again.items == dossier.items and again.profile == dossier.profile


class FakeBackend:
    def __init__(self, answer=None, error: Exception | None = None):
        self.answer, self.error, self.prompts = answer, error, []

    def ask(self, model, system, user, schema, temperature=0.0):
        self.prompts.append(user)
        if self.error:
            raise self.error
        return schema.model_validate(self.answer)


def blog_sid(dossier: research.Dossier) -> str:
    return next(i.sid for i in dossier.items if i.url == "https://example.com/blog/router")


def test_written_brief_keeps_only_what_the_sources_support(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    dossier = gather(tmp_path, [], [])
    post = next(i.sid for i in dossier.items if i.kind == "linkedin_post")
    repost = next(i.sid for i in dossier.items if i.kind == "linkedin_repost")
    blog = blog_sid(dossier)
    answer = {
        "summary": "Leads applied AI at Example Corp.",
        "place": [], "company": [],
        "made_or_said": [
            {"text": "Wrote the router launch post.", "sources": [blog], "quote": "could be outdated by Friday"},
            {"text": "Won a Turing Award.", "sources": [blog], "quote": "won the Turing Award in 2025"},
        ],
        "common_ground": [
            {"text": "Both care about regression tests for models.", "sources": [blog],
             "quote": "The model you choose today", "user_quote": "A fixed set of test questions is rerun after every change"},
            {"text": "Both went to Example University.", "sources": ["S1"], "quote": "Example University",
             "user_quote": "Example University"},
        ],
        "style": [
            {"text": "Opens launches with history and numbers.", "sources": [post], "quote": "Three years ago we built it"},
            {"text": "Talks about fundraising.", "sources": [repost], "quote": "We raised a round"},
        ],
        "openers": [
            {"text": "Your router post says the best model can be outdated by Friday.", "sources": [blog],
             "quote": "could be outdated by Friday",
             "bridge": "I rerun a fixed set of test questions after every change for the same reason.",
             "user_quote": "A fixed set of test questions is rerun"},
            {"text": "Your launch post was a good read.", "sources": [post], "quote": "Today we are launching our router",
             "bridge": "I led a team of 50 at Google.", "user_quote": "led a team of 50 at Google"},
        ],
    }
    backend = FakeBackend(answer)
    text, problems = research.write_brief(dossier, backend, "test-model", tmp_path, research.ResearchSettings())
    brief = leads.parse_brief(text)
    assert leads.check_brief(brief, strict=True) == []
    assert brief.meta["identity"] == "confirmed" and brief.meta["contact_id"] == 1
    assert "Turing" not in brief.section("What they have made")
    assert "Also found: How Example Corp routes models" in brief.section("What they have made")   # the talk
    assert "regression tests" in brief.section("Common ground")
    assert "Example University." not in brief.section("Common ground")   # the user never went there
    assert "Same city: Brooklyn" in brief.section("Common ground")        # found by plain matching
    assert "Three years ago" in brief.section("Communication style")
    assert "fundraising" not in brief.section("Communication style")      # a repost is not their voice
    assert len(brief.openers) == 2 and "Google" not in text.split("## Uncertain")[0]
    assert "for the same reason" in brief.openers[0]                      # a bridge backed by the user's files
    assert brief.openers[1].startswith("Your launch post was a good read. [")   # its bridge was not
    assert "dentist" in brief.section("Uncertain")
    assert sum("dropped" in p for p in problems) == 4
    assert "Head of Applied AI at Example Corp, since Aug 2019" in brief.section("Who they are")
    assert "the contact finder stored the title" in brief.section("Who they are").lower()
    # The model saw the confirmed items and the user's resume, never the unconfirmed ones.
    assert "Dr. Jane Doe, DDS" not in backend.prompts[0] and "fixed set of test questions" in backend.prompts[0]


def test_brief_still_written_when_the_model_fails(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    dossier = gather(tmp_path, [], [])
    text, problems = research.write_brief(dossier, FakeBackend(error=LLMError("Ollama is not running")),
                                          "test-model", tmp_path, research.ResearchSettings())
    brief = leads.parse_brief(text)
    assert leads.check_brief(brief, strict=True) == []
    assert any("did not write its part" in p for p in problems)
    assert len(brief.openers) == 2                          # built by code from checked facts
    assert "Too little of the contact's own writing" in brief.section("Uncertain")


def test_settings_from_config_ignore_unknown_keys():
    settings = research.ResearchSettings.from_yaml({"max_posts": 3, "web_searches": 1, "nonsense": True})
    assert (settings.max_posts, settings.web_searches, settings.youtube_search) == (3, 1, True)
    assert research.web_queries('Jane "J" Doe', "Example Corp", 1) == ['"Jane J Doe" "Example Corp" -site:linkedin.com']


def test_linkedin_can_be_turned_off(tmp_path: Path):
    seen = []
    dossier = gather(tmp_path, seen, [], linkedin=False)
    assert not any(r.url.host == "api.apify.com" for r in seen)
    assert any("LinkedIn reading is off" in n for n in dossier.notes)


def test_company_research_from_free_sources(tmp_path: Path):
    seen = []
    dossier = gather(tmp_path, seen, [])
    by_kind = {}
    for item in dossier.items:
        by_kind.setdefault(item.kind, []).append(item)
    [posting] = by_kind["posting"]
    assert posting.url == "https://jobs.example.com/4" and posting.sid
    [site] = by_kind["company_site"]
    assert site.url == "https://examplecorp.com" and "finance teams" in site.text and "x()" not in site.text
    assert "names Example Corp" in site.why
    news = [i.title for i in by_kind["news"]]
    assert news == ["Example Corp launches its model router (TechNews)"]   # not "ramp up"-style, not old, no brokers
    [person] = by_kind["news_person"]
    assert person.date == "2026-03-03" and "Jane Doe" in person.text
    # No credits: the company part used only the posting, the front page and Google News's RSS.
    company_hosts = {r.url.host for r in seen} - {"api.apify.com", "serpapi.com", "api.github.com",
                                                   "api.semanticscholar.org", "itunes.apple.com", "example.com",
                                                   "podcasts.example.com"}
    assert company_hosts == {"example.ai", "example.io", "examplecorp.com", "news.google.com"}   # guesses, then the hit


def test_company_part_in_the_brief(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    dossier = gather(tmp_path, [], [])
    site = next(i.sid for i in dossier.items if i.kind == "company_site")
    person = next(i.sid for i in dossier.items if i.kind == "news_person")
    answer = {"summary": "", "made_or_said": [], "common_ground": [], "style": [], "openers": [],
              "company": [{"text": "Sells cards and bill pay to finance teams.", "sources": [site],
                           "quote": "Cards, bill pay and accounting for finance teams"}],
              "place": [{"text": "Named head of applied AI in March 2026.", "sources": [person],
                         "quote": "names Jane Doe head of applied AI"},
                        {"text": "Runs the payments team.", "sources": [site], "quote": "runs the payments team"}]}
    text, problems = research.write_brief(dossier, FakeBackend(answer), "m", tmp_path, research.ResearchSettings())
    brief = leads.parse_brief(text)
    assert leads.check_brief(brief, strict=True) == []
    company = brief.section("The company")
    assert company.startswith("- Website: https://examplecorp.com")
    assert "Sells cards and bill pay" in company
    assert "In the company: Named head of applied AI" in brief.section("Who they are")
    assert "payments team" not in text.split("## Uncertain")[0]           # not in the source, so dropped


def test_company_part_added_to_material_gathered_before_it_existed(tmp_path: Path):
    dossier = gather(tmp_path, [], [])
    company_ids = {i.sid for i in dossier.items if i.kind in research.COMPANY_KINDS}
    dossier.items = [i for i in dossier.items if i.kind not in research.COMPANY_KINDS]
    highest = max(int(i.sid[1:]) for i in dossier.items if i.sid)
    client = httpx.Client(transport=httpx.MockTransport(world([])))
    assert research.add_company_research(dossier, client, research.ResearchSettings(), today="2026-12-14")
    added = [i for i in dossier.items if i.kind in research.COMPANY_KINDS]
    assert len(added) == len(company_ids)
    assert sorted(int(i.sid[1:]) for i in added) == list(range(highest + 1, highest + 1 + len(added)))
    assert not research.add_company_research(dossier, client, research.ResearchSettings(), today="2026-12-14")


def test_openers_may_not_claim_things_about_the_user_without_a_quote(tmp_path: Path, monkeypatch):
    assert not research.claims_about_user("I noticed your launch of the router.")
    assert not research.claims_about_user("I'm writing about the Applied AI Engineer role on your team.")
    assert research.claims_about_user("Your post resonated with work I've done on cost-aware routing.")
    assert research.claims_about_user("I noticed your post; my team built the same thing.")
    monkeypatch.chdir(tmp_path)
    dossier = gather(tmp_path, [], [])
    post = next(i.sid for i in dossier.items if i.kind == "linkedin_post")
    answer = {"summary": "", "place": [], "company": [], "made_or_said": [], "common_ground": [], "style": [],
              "openers": [{"text": "Your launch post resonated with routing work I have done.", "sources": [post],
                           "quote": "Today we are launching our router", "user_quote": ""},
                          {"text": "I noticed your launch post about the router.", "sources": [post],
                           "quote": "Today we are launching our router", "user_quote": ""}]}
    text, problems = research.write_brief(dossier, FakeBackend(answer), "m", tmp_path, research.ResearchSettings())
    brief = leads.parse_brief(text)
    assert brief.openers[0].startswith("I noticed your launch post")
    assert not any("routing work I have done" in o for o in brief.openers)
    assert any("opener whose facts could not be checked" in p for p in problems)


def test_a_quote_from_a_page_about_several_people_must_be_near_the_contacts_name():
    text = ("Speakers. Jane Doe leads applied AI at Example Corp. " + "Filler about the venue. " * 80 +
            "Sam Roe wrote the Token Casino essay.")
    assert research.near_name("leads applied AI", text, "Jane Doe")
    assert not research.near_name("wrote the Token Casino essay", text, "Jane Doe")


def test_headlines_must_name_the_company_not_the_word():
    assert research.headline_names_company("Corporate-Card Startup Ramp Raising Funds at $70 Billion Valuation", "Ramp")
    assert research.headline_names_company("Velosio partners with Ramp to integrate spend management", "Ramp")
    assert not research.headline_names_company("Caltrans Announces Daytime 101 Off-Ramp Closures", "Ramp")
    assert not research.headline_names_company("Skyroot Needs $500 Million to Ramp Up Launches", "Ramp")
    assert not research.headline_names_company("Factories ramp up output", "Ramp")
