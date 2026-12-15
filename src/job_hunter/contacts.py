"""Phase 2: for a posting worth pursuing, find one or two people tied to it and their work addresses.

Order of work, cheapest first:
  1. People the posting itself names.
  2. Web search for the likely hiring-manager and recruiter titles (names and titles only), and
     one search for LinkedIn posts announcing the opening, whose authors are often the person
     hiring. RocketReach search adds to this when a key is set; it is optional.
  3. Their LinkedIn profiles, read in one Apify run, replace search-result titles with each
     person's current title; anyone who has left the company is dropped (people.py).
  4. The model ranks the candidates by how close their area is to the role; fixed rules on the
     title then set the level and overrule the model's label: peers are not contacted.
  5. Hunter looks up each chosen person's address (about 1 credit).
  6. RocketReach lookup only when Hunter has nothing and RocketReach is set up
     (1 paid lookup, capped per run).
  7. Hunter verifies any address not already confirmed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Mapping, Protocol

from .config import ContactSettings
from .db import Database
from .http import ApiError
from .hunter import ClaimedEmail, Hunter
from .llm import LLMError
from .models import Candidate, CandidateRanking, JobAnalysis, RankedCandidate
from .people import apply_rules, enrich_from_profiles, hiring_post_query, parse_post_result
from .rocketreach import RocketReach, work_email
from .search import SerpApi, find_people

ProfileReader = Callable[[list[str]], list[dict]]  # LinkedIn URLs -> raw profiles (one Apify run)

MIN_RANK_SCORE = 50  # below this, a candidate is not worth an address lookup


class Ranker(Protocol):
    def rank_candidates(self, job: Mapping, analysis: JobAnalysis,
                        candidates: list[Candidate]) -> CandidateRanking: ...


@dataclass
class ContactReport:
    jobs: int = 0
    contacts: int = 0
    lookups: int = 0
    notes: list[str] = field(default_factory=list)


class Budget:
    """A hard cap on paid RocketReach lookups in one run."""

    def __init__(self, amount: int):
        self.left = amount

    def take(self) -> bool:
        if self.left <= 0:
            return False
        self.left -= 1
        return True


def _name_key(name: str) -> str:
    return " ".join(name.lower().split())


def gather_candidates(job: Mapping, analysis: JobAnalysis, settings: ContactSettings,
                      rocketreach: RocketReach | None, hunter: Hunter | None,
                      web: SerpApi | None = None) -> list[Candidate]:
    people = [
        Candidate(name=c.name.strip(), title=c.title, email=c.email.strip(), found_via="posting")
        for c in analysis.named_contacts if c.name.strip()
    ]
    if web is not None:
        people += find_people(web, job["company"], analysis, settings.web_searches_per_job,
                              settings.candidates_per_search)
        if settings.hiring_post_search:
            for item in web.google(hiring_post_query(job["company"], job["title"]), settings.candidates_per_search):
                author = parse_post_result(item, job["company"])
                if author:
                    people.append(author)
    if rocketreach is not None:
        for titles in (analysis.hiring_manager_titles, analysis.recruiter_titles):
            people += rocketreach.search(job["company"], job["company_domain"], titles,
                                         settings.candidates_per_search)
    if web is None and rocketreach is None and hunter is not None:
        # Last resort: ask Hunter who it knows at the company. Costs a credit per person returned.
        people += hunter.people(
            domain=job["company_domain"], company=job["company"],
            job_titles=analysis.hiring_manager_titles + analysis.recruiter_titles,
        )
    merged: dict[str, Candidate] = {}
    for person in people:
        key = _name_key(person.name)
        known = merged.get(key)
        if known is None:
            merged[key] = person
            continue
        # The same person from two places: keep the first record, fill its blanks.
        for attr in ("title", "location", "linkedin_url", "email", "email_status", "employer_domain", "note"):
            if not getattr(known, attr):
                setattr(known, attr, getattr(person, attr))
        known.rocketreach_id = known.rocketreach_id or person.rocketreach_id
        known.hiring = known.hiring or person.hiring
    return list(merged.values())


def contact_order(ranking: CandidateRanking, candidates: list[Candidate] | None = None) -> list[RankedCandidate]:
    """Who to try, in order.

    Anyone the posting itself names comes first: that is the strongest signal there is.
    Then the best hiring manager and the best recruiter, then everyone else by score.
    """
    eligible = sorted(
        (r for r in ranking.ranked if r.score >= MIN_RANK_SCORE and r.role != "other"),
        key=lambda r: -r.score,
    )
    head = [r for r in eligible if candidates and (candidates[r.index].found_via == "posting"
                                                    or candidates[r.index].hiring)]
    for role in ("hiring_manager", "recruiter"):
        if any(r.role == role for r in head):
            continue
        best = next((r for r in eligible if r.role == role), None)
        if best:
            head.append(best)
    return head + [r for r in eligible if r not in head]


def resolve_email(person: Candidate, domain: str, company: str, rocketreach: RocketReach | None,
                  hunter: Hunter | None, budget: Budget, report: ContactReport) -> tuple[str, str, str] | None:
    """Find and check one person's work address. Returns (address, status, source) or None."""
    email, status, source = person.email, person.email_status, person.found_via
    if not email and hunter is not None:
        found = hunter.find_email(person.name, domain=domain, company=company)
        if found:
            email, status, source = found.email, found.status, "hunter"
    if not email and rocketreach is not None and person.rocketreach_id and budget.take():
        report.lookups += 1
        picked = work_email(rocketreach.lookup(person.rocketreach_id))
        if picked:
            (email, status), source = picked, "rocketreach"
    if not email:
        return None
    if status != "valid" and hunter is not None:
        status = hunter.verify(email)
    return email.lower(), status or "unknown", source


def is_sendable(status: str, settings: ContactSettings) -> bool:
    return status == "valid" or (status == "accept_all" and settings.allow_accept_all)


def find_contacts_for_job(db: Database, settings: ContactSettings, job: Mapping, analysis: JobAnalysis,
                          ranker: Ranker, rocketreach: RocketReach | None, hunter: Hunter | None,
                          budget: Budget, report: ContactReport, log: Callable[[str], None],
                          web: SerpApi | None = None, profiles: ProfileReader | None = None) -> int:
    """Returns how many contacts with a usable address were saved for this job."""
    label = f"#{job['id']} {job['company']} - {job['title']}"
    candidates = gather_candidates(job, analysis, settings, rocketreach, hunter, web)
    if candidates and profiles is not None and settings.profile_lookup:
        candidates = enrich_from_profiles(candidates, job["company"], profiles, settings.max_profiles_per_job, log)
    if not candidates:
        db.set_job_status(job["id"], "no_contacts")
        log(f"  {label}: nobody found")
        return 0

    domain = job["company_domain"] or next((c.employer_domain for c in candidates if c.employer_domain), "")
    if domain:
        db.set_company_domain(job["id"], domain)

    ranking = ranker.rank_candidates(job, analysis, candidates)
    db.log_usage("model", "rank_candidates", job_id=job["id"])
    relations: dict[int, str] = {}
    ruled = []
    for item in ranking.ranked:
        fixed, relations[item.index] = apply_rules(item, candidates[item.index], job)
        ruled.append(fixed)
    ranking = CandidateRanking(ranked=sorted(ruled, key=lambda r: -r.score))

    usable = 0
    order = contact_order(ranking, candidates)
    for ranked in order[: settings.per_job * 3]:  # bounded: stop chasing after a few misses
        if usable >= settings.per_job:
            break
        person = candidates[ranked.index]
        try:
            resolved = resolve_email(person, domain, job["company"], rocketreach, hunter, budget, report)
        except ClaimedEmail:
            # This person has asked not to be contacted. Record that so no later run tries again.
            db.save_contact(job["id"], person, ranked.role, ranked.score, ranked.reason, "", do_not_contact=True,
                            relation=relations.get(ranked.index, ""))
            continue
        if resolved is None:
            continue
        person.email, person.email_status, source = resolved
        if db.is_suppressed(person.email):
            continue
        db.save_contact(job["id"], person, ranked.role, ranked.score, ranked.reason, source,
                        relation=relations.get(ranked.index, ""))
        if is_sendable(person.email_status, settings):
            usable += 1
            log(f"  {label}: {person.name} ({person.title or ranked.role}, {relations.get(ranked.index, '?')}) "
                f"- address {person.email_status}")

    db.set_job_status(job["id"], "contacts_found" if usable else "no_contacts")
    if not usable:
        log(f"  {label}: {len(candidates)} people considered, no usable address")
    return usable


def find_contacts(db: Database, settings: ContactSettings, ranker: Ranker,
                  rocketreach: RocketReach | None, hunter: Hunter | None,
                  job_id: int | None = None, limit: int | None = None,
                  log: Callable[[str], None] = print, web: SerpApi | None = None,
                  profiles: ProfileReader | None = None) -> ContactReport:
    if hunter is None and rocketreach is None:
        # Web search finds names; only Hunter or RocketReach can turn a name into an address.
        raise ValueError("Set HUNTER_API_KEY (or ROCKETREACH_API_KEY) in .env: an address source is needed.")
    report = ContactReport()
    budget = Budget(settings.max_rocketreach_lookups_per_run)
    if job_id is not None:
        row = db.job(job_id)
        jobs = [row] if row else []
    else:
        jobs = db.jobs_needing_contacts(settings.min_fit_score, limit)

    for job in jobs:
        analysis = db.analysis(job["id"])
        if analysis is None:
            report.notes.append(f"#{job['id']} has not been analysed yet; run `job-hunter analyze` first")
            continue
        try:
            report.contacts += find_contacts_for_job(
                db, settings, job, analysis, ranker, rocketreach, hunter, budget, report, log, web, profiles
            )
        except ApiError as exc:
            # Bad key, no credits left or a rate limit: the next job would fail the same way.
            report.notes.append(f"stopped at #{job['id']}: {exc}")
            break
        except LLMError as exc:
            report.notes.append(f"#{job['id']}: {exc}")
            if exc.fatal:
                break
            continue
        report.jobs += 1
    if budget.left == 0 and rocketreach is not None:
        report.notes.append(
            f"reached the cap of {settings.max_rocketreach_lookups_per_run} RocketReach lookups for one run"
        )
    return report
