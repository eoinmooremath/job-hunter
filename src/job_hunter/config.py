"""Settings read from config.yaml. Secrets come from the environment, never from this file."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from .text import has_any_term


class Search(BaseModel):
    """One keyword search run against the aggregator sources."""

    keywords: str
    location: str = ""
    # LinkedIn only: on-site, remote or hybrid; empty means all. LinkedIn's results do not say
    # which a job is, so a search for remote jobs only is how remote jobs are recognised.
    workplace_types: list[Literal["onsite", "remote", "hybrid"]] = Field(default_factory=list)


class Filters(BaseModel):
    """Free checks applied to every posting before it is stored or sent to the model."""

    title_include: list[str] = Field(default_factory=list)  # keep if any matches; empty keeps all
    title_exclude: list[str] = Field(default_factory=list)  # drop if any matches
    location_include: list[str] = Field(default_factory=list)  # keep if any matches; empty keeps all
    location_exclude: list[str] = Field(default_factory=list)  # drop if any matches, e.g. "Remote - France"
    max_age_days: int | None = 30


class WatchEntry(BaseModel):
    ats: Literal["greenhouse", "lever", "ashby"]
    slug: str
    name: str = ""


class AtsSettings(BaseModel):
    enabled: bool = True


class JSearchSettings(BaseModel):
    enabled: bool = False
    date_posted: str = "week"  # all | today | 3days | week | month
    country: str = "us"
    pages: int = 1


class ApifyLinkedInSettings(BaseModel):
    enabled: bool = False
    actor: str = "sones~linkedin-jobs-scraper-lowcost"
    posted_within: str = "week"  # day | week | month | any
    max_jobs_per_search: int = 50
    extra_input: dict = Field(default_factory=dict)  # merged into the actor input as-is


class WellfoundSettings(BaseModel):
    enabled: bool = False
    actor: str = "blackfalcondata~wellfound-scraper"
    max_results_per_search: int = 30  # each job costs about $0.003 of Apify credit
    remote: bool = True  # search remote jobs for each keyword phrase
    locations: list[str] = Field(default_factory=list)  # Wellfound city slugs, e.g. "los-angeles"
    remote_countries: list[str] = Field(default_factory=lambda: ["United States"])  # keep remote jobs open to these
    experience_level: str = ""  # entry | mid | senior | staff; blank means any
    extra_input: dict = Field(default_factory=dict)  # merged into the actor input as-is


class Sources(BaseModel):
    ats: AtsSettings = Field(default_factory=AtsSettings)
    jsearch: JSearchSettings = Field(default_factory=JSearchSettings)
    apify_linkedin: ApifyLinkedInSettings = Field(default_factory=ApifyLinkedInSettings)
    wellfound: WellfoundSettings = Field(default_factory=WellfoundSettings)


class LLMSettings(BaseModel):
    provider: Literal["ollama", "anthropic"] = "ollama"  # local models, or Claude
    parse_model: str = "qwen3.5:4b"  # reads postings: high volume, so small and fast
    fit_model: str = ""  # checks the resume against each requirement; blank means parse_model
    rank_model: str = ""  # ranks contacts; blank means the same as parse_model
    draft_model: str = ""  # writes the emails (Phase 3); blank means not chosen yet
    ollama_host: str = "http://localhost:11434"
    context_tokens: int = 16384  # Ollama's own default is too small for a posting plus a resume
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"  # Claude only


class ContactSettings(BaseModel):
    min_fit_score: int = 60  # only look up contacts for jobs scoring at least this
    per_job: int = 2  # how many people to end up with per posting
    candidates_per_search: int = 10  # results to consider per search (web or RocketReach)
    web_searches_per_job: int = 3  # SerpApi searches spent on one posting, at most
    max_rocketreach_lookups_per_run: int = 10  # hard cap on paid lookups in one run
    allow_accept_all: bool = False  # keep addresses at domains that accept any address
    profile_lookup: bool = True  # read real titles from LinkedIn profiles through Apify (needs APIFY_TOKEN)
    max_profiles_per_job: int = 10  # profiles read per posting, in one Apify run (about $0.004 each)
    hiring_post_search: bool = True  # one more search per posting, for LinkedIn posts announcing it


class SenderSettings(BaseModel):
    """Who the emails are from. Used only in text the code adds; the model never sees these."""

    name: str = ""
    email: str = ""
    phone: str = ""
    calendar_url: str = ""
    linkedin_url: str = ""
    process_url: str = ""  # public page or repository that explains how the pipeline works


DEFAULT_DISCLOSURE = (
    "A note on how this reached you: I built a small pipeline that reads job postings, works out "
    "who is likely to be hiring, and drafts a first version of this email. I read, edit and send "
    "each one myself. It is also one of two versions I am testing, to learn what makes a cold "
    "email worth reading."
)

LAYOUTS = {
    # The same paragraphs in a different order: the one thing the experiment varies.
    "disclosure_late": ("opening", "fit", "disclosure", "closing", "opt_out"),
    "disclosure_early": ("opening", "disclosure", "fit", "closing", "opt_out"),
}


class OutreachSettings(BaseModel):
    variants: list[Literal["disclosure_late", "disclosure_early"]] = Field(
        default_factory=lambda: ["disclosure_late", "disclosure_early"]
    )
    max_words: int = 220
    temperature: float = 0.6  # local models only; some variety reads better than none
    disclosure: str = DEFAULT_DISCLOSURE
    closing: str = "I would much rather talk than automate."
    opt_out: str = "If this is not relevant to you, say so and I will not write again."


class ResumeProfile(BaseModel):
    """One version of the resume, and the kind of job it is used for."""

    name: str
    path: str
    title: str = ""  # how the sender describes themselves when writing about these jobs
    # Words in a job title that select this resume. A profile with none is the default.
    match_titles: list[str] = Field(default_factory=list)

    def read(self) -> str:
        path = Path(self.path)
        return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


class Config(BaseModel):
    database: str = "data/job_hunter.db"
    resume_path: str = "data/master_resume.md"  # used only when `resumes` is empty
    resumes: list[ResumeProfile] = Field(default_factory=list)
    # Your skills with your own levels and years. When the file exists, fit is scored from it
    # (see skills.py); otherwise from quotes of the resume.
    skills_path: str = "data/skills.yaml"
    # Write-ups of your own projects (Markdown), citable in emails like resume lines: a quote from
    # one is checked against these files as strictly as a quote from the resume.
    project_files: list[str] = Field(default_factory=list)
    # Your standard answers for application forms (see applicant.example.yaml).
    applicant_path: str = "data/applicant.yaml"
    searches: list[Search] = Field(default_factory=list)
    filters: Filters = Field(default_factory=Filters)
    watchlist: list[WatchEntry] = Field(default_factory=list)
    sources: Sources = Field(default_factory=Sources)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    contacts: ContactSettings = Field(default_factory=ContactSettings)
    sender: SenderSettings = Field(default_factory=SenderSettings)
    outreach: OutreachSettings = Field(default_factory=OutreachSettings)

    @property
    def drafts_dir(self) -> Path:
        return Path(self.database).parent / "drafts"

    def resume_profiles(self) -> list[ResumeProfile]:
        return list(self.resumes) or [ResumeProfile(name="default", path=self.resume_path)]

    def pick_resume(self, job_title: str) -> ResumeProfile:
        """The resume for a job: the first profile whose `match_titles` appears in the job's
        title, otherwise the default profile (the first one with no `match_titles`)."""
        profiles = self.resume_profiles()
        for profile in profiles:
            if profile.match_titles and has_any_term(job_title, profile.match_titles):
                return profile
        return next((p for p in profiles if not p.match_titles), profiles[0])

    def resume_named(self, name: str) -> ResumeProfile | None:
        return next((p for p in self.resume_profiles() if p.name == name), None)

    def projects_text(self) -> str:
        """The project write-ups, joined; missing files are skipped."""
        texts = [Path(p).read_text(encoding="utf-8").strip() for p in self.project_files if Path(p).is_file()]
        return "\n\n".join(t for t in texts if t)


def load_config(path: str | Path = "config.yaml") -> Config:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(
            f"{path} not found. Copy config.example.yaml to config.yaml and edit it."
        )
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return Config.model_validate(data)
