"""Data shapes passed between the sources, the database and the analysis step."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class JobPosting(BaseModel):
    """One posting as returned by a source, before it is stored."""

    source: str  # greenhouse | lever | ashby | jsearch | apify_linkedin
    source_id: str
    company: str
    title: str
    location: str = ""
    country: str = ""
    remote: bool | None = None
    team: str = ""
    url: str = ""
    apply_url: str = ""
    # Every apply link the source listed; used to discover company job boards.
    apply_links: list[str] = Field(default_factory=list)
    company_domain: str = ""
    description: str = ""
    posted_at: datetime | None = None


class NamedContact(BaseModel):
    """A person the posting itself names."""

    name: str = Field(description="Full name exactly as written in the posting.")
    title: str = Field(description="Their job title if the posting states it, otherwise an empty string.")
    email: str = Field(description="Their email address if the posting states it, otherwise an empty string.")


Seniority = Literal["intern", "junior", "mid", "senior", "staff", "manager", "director", "executive", "unknown"]


class PostingFacts(BaseModel):
    """What the model extracts from one posting. It does not see the resume for this step."""

    summary: str = Field(description="One or two plain sentences on what the role is.")
    responsibilities: list[str] = Field(description="The main things the person will do, at most 8, each a short phrase.")
    must_haves: list[str] = Field(description="Requirements the posting presents as required, at most 8.")
    nice_to_haves: list[str] = Field(description="Requirements the posting presents as preferred or a bonus, at most 6.")
    seniority: Seniority
    team: str = Field(description="The team or department the role sits in, or an empty string if not stated.")
    reports_to: str = Field(description="The title this role reports to if the posting states it, otherwise an empty string.")
    hiring_manager_titles: list[str] = Field(
        description="Two to four job titles the hiring manager for this role most likely holds at this company, most likely first."
    )
    recruiter_titles: list[str] = Field(
        description="Two or three job titles the recruiter handling this role most likely holds, most likely first."
    )
    named_contacts: list[NamedContact] = Field(
        description="People the posting names as a contact, recruiter or manager. Empty if none are named."
    )


Verdict = Literal["met", "partly", "missing"]


class Judgement(BaseModel):
    """The model's call on one requirement. The evidence comes before the verdict on purpose."""

    number: int = Field(description="The requirement's number from the list.")
    requirement: str = Field(description="The requirement, copied from the list.")
    evidence: str = Field(
        description="The one phrase or sentence from the resume that best shows this requirement, copied "
                    "character for character. Do not paraphrase, shorten with ellipses, or combine separate "
                    "passages. An empty string if nothing in the resume shows it."
    )
    verdict: Verdict = Field(
        description="met: the evidence shows the requirement itself, at the level asked for. partly: the "
                    "evidence shows related experience, or the requirement at a lower level. missing: the "
                    "resume shows nothing for it."
    )


class FitJudgements(BaseModel):
    judgements: list[Judgement] = Field(description="One entry for every numbered requirement, in the list's order.")


Area = Literal[
    "ai", "software", "data", "cloud", "math", "research", "communication",
    "customer", "sales", "leadership", "strategy", "domain", "education", "other",
]


class SkillMatch(BaseModel):
    """Which of the user's listed skills one requirement is about. The model judges nothing else."""

    number: int = Field(description="The requirement's number from the list.")
    requirement: str = Field(description="The requirement, copied from the list.")
    area: Area = Field(description="The one area this requirement belongs to, from the list of areas.")
    skill_ids: list[str] = Field(
        description="Ids of the listed skills that cover this requirement, at most 3, best first. "
                    "An empty list if none does."
    )
    closeness: Literal["same", "related", "none"] = Field(
        description="same: the first skill is the very thing the requirement asks for. related: it overlaps "
                    "but is a different activity, tool or setting. none: no skill was given."
    )


class SkillMatches(BaseModel):
    matches: list[SkillMatch] = Field(description="One entry for every numbered requirement, in the list's order.")


class RequirementCheck(BaseModel):
    """One requirement after the code has checked the model's evidence against the resume."""

    requirement: str
    required: bool  # a must-have (True) or a nice-to-have (False)
    verdict: Verdict  # what counts toward the score; never better than the evidence supports
    evidence: str = ""  # the resume passage, confirmed to be in the resume
    skill: str = ""  # the skill from skills.yaml that earned the credit, when scoring by skills
    too_few_years: bool = False  # asks for at least twice the years your skills list shows
    claimed: Verdict | None = None  # the model's own verdict; None if it gave no answer
    note: str = ""  # why the code overrode the model, if it did


class JobAnalysis(PostingFacts):
    """A posting's facts plus, once a resume has been checked against it, each requirement's result.

    The fit score is not stored here: it is computed from `checks` (see fit.py).
    """

    checks: list[RequirementCheck] = Field(default_factory=list)


ContactRole = Literal["hiring_manager", "recruiter", "other"]


class Candidate(BaseModel):
    """A person who might be tied to a posting, before an email is known."""

    name: str
    title: str = ""
    location: str = ""
    linkedin_url: str = ""
    email: str = ""
    email_status: str = ""
    found_via: str = ""  # posting | web_search | hiring_post | rocketreach | hunter
    note: str = ""  # extra context for ranking, such as a search-result snippet
    rocketreach_id: int | None = None
    employer_domain: str = ""
    hiring: bool = False  # their profile or a post of theirs says they are hiring
    title_source: str = ""  # profile when the title was read from their LinkedIn profile


def _require_posting_quote(schema: dict) -> None:
    # Optional in Python (older stored drafts have none), but required in what the model is asked
    # for: models leave optional fields out.
    if "posting_quote" not in schema.setdefault("required", []):
        schema["required"].append("posting_quote")


class Match(BaseModel):
    model_config = {"json_schema_extra": _require_posting_quote}

    need: str = Field(description="One thing the posting asks for, in a few words taken from the posting.")
    posting_quote: str = Field(
        default="",
        description="The posting's own words for this need, copied character for character from the posting: "
                    "one short sentence or the bold lead of a bullet, such as \"Design and deliver production-grade "
                    "agents.\" Never paraphrase.",
    )
    resume_quote: str = Field(
        description="Words copied character for character from the resume or projects that show the sender has "
                    "done this: one sentence at most. Do not paraphrase, shorten with ellipses, or combine "
                    "separate passages."
    )


class EmailDraft(BaseModel):
    """The parts of an email the model writes. Everything else is added by code."""

    matches: list[Match] = Field(
        description="The two or three strongest overlaps between what the posting asks for and what the resume "
                    "shows. Choose these first; the fit paragraph may rely only on them."
    )
    subject: str = Field(description="Subject line of at most 8 words that names the role. No exclamation marks.")
    opening: str = Field(
        description="One or two complete sentences starting with \"I\": who the sender is in a few words, the "
                    "role they are writing about, and why they are writing to this person in particular."
    )
    fit: str = Field(
        description="Two to four first-person sentences connecting the matches to the role: what the posting "
                    "needs, and what the sender has done that meets it. Facts from the resume only."
    )


class RankedCandidate(BaseModel):
    index: int = Field(description="The candidate's number from the list you were given.")
    role: ContactRole
    score: int = Field(description="0 to 100: how likely this person is involved in hiring for this specific role.")
    reason: str = Field(description="One short sentence on why.")


class CandidateRanking(BaseModel):
    ranked: list[RankedCandidate] = Field(description="Every candidate from the list, best first.")
