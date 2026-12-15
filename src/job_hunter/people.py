"""Who a contact really is, decided by code rather than trusted to the ranking model.

Three problems this fixes:

- Titles from search results are often wrong: a location ("New York, New York, United States"),
  a fragment ("Codex", "US") or a headline. `enrich_from_profiles` reads each person's LinkedIn
  profile through the Apify actor lead research already uses (about $0.004 a profile, one run per
  job) and takes the title of their current role at the company. A profile that shows the
  company only as a past employer drops the person: they have left.
- The model labels nearly everyone who is not a recruiter "hiring_manager", even people it
  describes as peers. `relation_from_title` sorts titles into levels by fixed rules, and
  `apply_rules` overrules the model with them: an individual contributor is a peer and is not
  contacted (unless the posting names them or their profile says they are hiring), a
  recruiting title is a recruiter, and an executive ranks below a manager or director.
- Hiring managers often announce openings in LinkedIn posts. `hiring_post_query` and
  `parse_post_result` find the authors of such posts through the same Google search.
"""

from __future__ import annotations

import re
from typing import Callable, Mapping

import httpx

from .dedupe import norm_company
from .http import ApiError
from .models import Candidate, RankedCandidate
from .search import _looks_like_place, clean_name

# What a contact is to the opening. Stored on the contact and shown on the dashboard.
RELATIONS = ("manager", "director", "executive", "recruiter", "peer", "unrelated", "unknown", "left")
RELATION_LABELS = {
    "manager": "Team manager", "director": "Director / head", "executive": "Executive",
    "recruiter": "Recruiter", "peer": "Peer (not hiring)", "unrelated": "Other team", "unknown": "Title unknown",
    "left": "Left the company",
}
# A draft to someone in one of these gets a warning to read before approving.
WARN_RELATIONS = {
    "peer": "{name}'s title is {title}: an individual contributor, likely a peer rather than the person hiring.",
    "unrelated": "{name} ({title}) works in a different area from this role.",
    "executive": "{name} is an executive ({title}): at a large company they may be too senior to read this.",
    "unknown": "{name}'s current title could not be confirmed.",
    "left": "{name}'s LinkedIn profile shows {company} only as a past employer: they seem to have left.",
}

_RECRUITER = re.compile(r"\b(recruit\w*|talent|sourc(er|ing)|people partner|human resources|hr business partner|"
                        r"hiring partner|staffing)\b", re.I)
_EXECUTIVE = re.compile(r"\b(chief|ceo|cto|cfo|coo|cio|cpo|cdo|caio|president|co-?founder|founder|"
                        r"vp|svp|evp|vice president|managing director|general manager|partner)\b", re.I)
_DIRECTOR = re.compile(r"\b(director|head)\b", re.I)
_MANAGER = re.compile(r"\b(manager|mgr|team lead|tech lead|technical lead|engineering lead|lead|leads|leading|"
                      r"supervisor)\b", re.I)
_ROLE_NOUN = re.compile(r"\b(engineer|scientist|developer|architect|analyst|designer|researcher|consultant|"
                        r"specialist|associate|staff|member|intern|student|programmer|administrator|"
                        r"advisor|strategist|officer|manager|director|head|lead|recruiter|founder|"
                        r"president|partner|owner|ceo|cto|vp)\b", re.I)
_HIRING = re.compile(r"\b(we'?re hiring|i'?m hiring|is hiring|are hiring|hiring for|#hiring|hiring engineers|"
                     r"hiring (a|an|ml|ai|data|software|senior|staff|founding))\b", re.I)
_STOP = {"senior", "sr", "junior", "jr", "staff", "principal", "lead", "i", "ii", "iii", "iv", "the", "of", "and",
         "for", "a", "an", "to", "in", "at", "with", "on", "team", "remote", "us", "usa", "hybrid", "new", "york",
         "founding", "level", "&", "-", "/", "|", ","}


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9+#]+", (text or "").lower()) if w not in _STOP and len(w) > 1}


def same_job(title: str, job_title: str) -> bool:
    """True when a person's title is essentially the opening's own title: they would be a peer."""
    mine, theirs = _words(job_title), _words(title)
    if not mine or not theirs:
        return False
    overlap = len(mine & theirs)
    return overlap >= 2 and overlap / len(mine) >= 0.6 or theirs == mine


def relation_from_title(title: str, job_title: str = "") -> str:
    """The contact's level from their title alone: recruiter, executive, director, manager, peer
    (an individual contributor) or unknown (no usable title)."""
    title = " ".join((title or "").split())
    if not title or _looks_like_place(title) or not _ROLE_NOUN.search(title):
        return "unknown"
    if _RECRUITER.search(title):
        return "recruiter"
    if _EXECUTIVE.search(title):
        return "executive"
    if _DIRECTOR.search(title):
        return "director"
    if _MANAGER.search(title) and not same_job(title, job_title):
        return "manager"
    return "peer"


def says_hiring(*texts: str) -> bool:
    return any(_HIRING.search(t or "") for t in texts)


# Score changes for each level, after the model's score for how close the person's team is.
ADJUST = {"manager": 5, "director": 0, "executive": -15, "recruiter": 0, "unknown": 0}
PEER_CAP = 35         # below MIN_RANK_SCORE in contacts.py: peers are not contacted
UNKNOWN_CAP = 60      # a person whose title could not be read is a weak bet
HIRING_BONUS = 15     # their own profile or post says they are hiring


def apply_rules(ranked: RankedCandidate, person: Candidate, job: Mapping) -> tuple[RankedCandidate, str]:
    """The model's ranking with the title rules applied. Returns (ranking, relation)."""
    relation = relation_from_title(person.title, job["title"])
    score, role, notes = ranked.score, ranked.role, []
    named = person.found_via == "posting"
    hiring = person.hiring
    if relation == "recruiter":
        role = "recruiter"
    elif relation in ("manager", "director", "executive"):
        if ranked.role == "other":
            relation = "unrelated"  # a leader, but the model judged their area far from this role
        else:
            role = "hiring_manager"
    elif relation == "peer":
        if named or hiring:
            role = "hiring_manager" if ranked.role != "recruiter" else "recruiter"
            notes.append("named in the posting" if named else "says they are hiring")
        else:
            role = "other"
            score = min(score, PEER_CAP)
            notes.append("an individual contributor, not the person hiring")
    elif relation == "unknown":
        score = min(score, UNKNOWN_CAP)
        notes.append("title not known")
    score += ADJUST.get(relation, 0)
    if relation == "executive":
        notes.append("an executive: may be too senior to read this")
    if hiring and relation != "peer":
        score += HIRING_BONUS
        notes.append("says they are hiring")
    score = max(0, min(100, score))
    reason = ranked.reason.strip()
    if notes:
        reason = f"{reason} ({'; '.join(notes)})" if reason else "; ".join(notes).capitalize()
    return ranked.model_copy(update={"role": role, "score": score, "reason": reason}), relation


# ---- real titles from LinkedIn profiles ---------------------------------------------------------


def _public_id(url: str) -> str:
    match = re.search(r"linkedin\.com/in/([^/?#]+)", url or "", re.I)
    return match.group(1).lower().rstrip("/") if match else ""


def current_role(profile: dict, company: str) -> tuple[str, str]:
    """(title, state) from a cleaned profile: state is current, left or unknown."""
    wanted = norm_company(company)

    def at_company(name: str) -> bool:
        have = norm_company(name or "")
        return bool(have) and (wanted in have or have in wanted)

    experience = profile.get("experience") or []
    current = [e for e in experience if (e.get("end") or "Present").lower() == "present"]
    for entry in current:
        if at_company(entry.get("company", "")):
            title = entry.get("title", "")
            if not _ROLE_NOUN.search(title):
                # A bare "Engineering" position: the real title is often the description's first
                # line ("Head of Applied AI") or the headline.
                first = (entry.get("description") or "").strip().splitlines()
                for extra in (first[0] if first else "", profile.get("headline", "")):
                    extra = re.split(r"\s+(?:at|@)\s+|\s*\|\s*", extra.strip(), maxsplit=1)[0].strip()
                    if extra and _ROLE_NOUN.search(extra) and len(extra) <= 80:
                        return extra, "current"
            return title, "current"
    if any(at_company(e.get("company", "")) for e in experience):
        return "", "left"
    headline = profile.get("headline", "")
    if headline and re.search(rf"\b(at|@)\s+{re.escape(company)}\b", headline, re.I):
        return re.split(r"\s+(?:at|@)\s+", headline, maxsplit=1, flags=re.I)[0].strip(), "current"
    return "", "unknown"


def enrich_from_profiles(candidates: list[Candidate], company: str, run_actor: Callable[[list[str]], list[dict]],
                         limit: int, log: Callable[[str], None] = lambda _: None) -> list[Candidate]:
    """Replace search-result titles with each person's current title from their LinkedIn profile,
    mark anyone whose profile says they are hiring, and drop anyone who has left the company.

    `run_actor` takes LinkedIn URLs and returns raw profile items (one Apify run). A failure keeps
    the search-result titles: the rules then work from those.
    """
    from .research import clean_profile

    urls = [c.linkedin_url for c in candidates if c.linkedin_url and c.found_via != "posting"][: max(limit, 0)]
    if not urls:
        return candidates
    try:
        raw = run_actor(urls)
    except (ApiError, httpx.HTTPError) as exc:
        log(f"    profiles not read ({exc}); using search-result titles")
        return candidates
    profiles = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        cleaned = clean_profile(item)
        key = (cleaned.get("public_id") or _public_id(item.get("linkedinUrl") or item.get("url") or "")).lower()
        if key:
            profiles[key] = cleaned
    kept = []
    for person in candidates:
        profile = profiles.get(_public_id(person.linkedin_url))
        if profile is None:
            kept.append(person)
            continue
        title, state = current_role(profile, company)
        if state == "left":
            log(f"    {person.name}: profile shows {company} only as a past employer; dropped")
            continue
        if title:
            person.title = title
            person.title_source = "profile"
        person.hiring = person.hiring or bool(profile.get("hiring")) or says_hiring(profile.get("headline", ""),
                                                                                    profile.get("about", ""))
        if profile.get("city") and not person.location:
            person.location = profile["city"]
        if profile.get("headline"):
            person.note = f"headline: {profile['headline']}" + (f" / {person.note}" if person.note else "")
        kept.append(person)
    return kept


# ---- re-checking contacts already found -----------------------------------------------------------


def recheck_contacts(db, rows: list, run_actor: Callable[[list[str]], list[dict]] | None,
                     log: Callable[[str], None] = print) -> dict[str, int]:
    """Re-label contacts found before these rules existed: read their profiles (one Apify run for
    all of them, when `run_actor` is given), apply the title rules, and add a warning to any draft
    still waiting for review when the person turns out to be a peer, in another area, an
    executive, unconfirmed, or gone. Addresses and sent emails are left alone."""
    import json

    from .research import clean_profile

    profiles: dict[str, dict] = {}
    urls = sorted({r["linkedin_url"] for r in rows if r["linkedin_url"]})
    if run_actor is not None and urls:
        try:
            for item in run_actor(urls):
                if isinstance(item, dict):
                    cleaned = clean_profile(item)
                    key = (cleaned.get("public_id") or _public_id(item.get("linkedinUrl") or "")).lower()
                    if key:
                        profiles[key] = cleaned
        except (ApiError, httpx.HTTPError) as exc:
            log(f"profiles not read ({exc}); re-labelling from the stored titles")
    counts: dict[str, int] = {}
    for row in rows:
        person = Candidate(name=row["name"], title=row["title"], linkedin_url=row["linkedin_url"],
                           found_via=row["found_via"], hiring=bool(row["hiring"]) if "hiring" in row.keys() else False)
        profile = profiles.get(_public_id(row["linkedin_url"]))
        relation_override = ""
        if profile is not None:
            title, state = current_role(profile, row["company"])
            if state == "left":
                relation_override = "left"
            elif title:
                person.title, person.title_source = title, "profile"
            person.hiring = person.hiring or bool(profile.get("hiring")) or says_hiring(
                profile.get("headline", ""), profile.get("about", ""))
        reason = re.sub(r"\s*\((?:[^()]*(?:individual contributor|title not known|executive|hiring|named)[^()]*)\)$",
                        "", row["rank_reason"] or "")
        base = RankedCandidate(index=0, role=row["role"] if row["role"] in ("hiring_manager", "recruiter", "other")
                               else "other", score=row["rank_score"] or 0, reason=reason)
        fixed, relation = apply_rules(base, person, {"title": row["job_title"]})
        if relation_override:
            relation, fixed = relation_override, fixed.model_copy(update={"role": "other", "score": 0})
        db.update_contact_identity(row["id"], person.title, person.title_source, fixed.role, relation,
                                   fixed.score, fixed.reason, person.hiring)
        counts[relation] = counts.get(relation, 0) + 1
        change = "" if row["title"] == person.title else f' (title was "{row["title"]}")'
        log(f"  #{row['id']} {row['name']}, {row['company']}: {person.title or '?'}{change} -> "
            f"{RELATION_LABELS[relation]}, {fixed.role}, score {fixed.score}")
        warning = WARN_RELATIONS.get(relation)
        if warning:
            text = warning.format(name=row["name"], title=person.title or "unknown", company=row["company"])
            for email in db.conn.execute("SELECT id, warnings FROM emails WHERE contact_id = ? AND status = 'draft'",
                                         (row["id"],)).fetchall():
                try:
                    warnings = json.loads(email["warnings"] or "[]")
                except ValueError:
                    warnings = []
                if text not in warnings:
                    db.conn.execute("UPDATE emails SET warnings = ? WHERE id = ?",
                                    (json.dumps(warnings + [text]), email["id"]))
            db.conn.commit()
    return counts


# ---- authors of hiring posts ---------------------------------------------------------------------

_POST_LINK = re.compile(r"linkedin\.com/posts/([a-z0-9-]+?)_", re.I)


def hiring_post_query(company: str, job_title: str) -> str:
    """One Google search for LinkedIn posts announcing this opening."""
    words = [w for w in re.findall(r"[A-Za-z0-9+#]+", job_title) if w.lower() not in _STOP][:3]
    role = " ".join(words) or job_title
    return f'site:linkedin.com/posts "{company.replace(chr(34), "")}" hiring "{role}"'


def parse_post_result(item: dict, company: str) -> Candidate | None:
    """The author of a LinkedIn post that says the company is hiring, or None."""
    link = item.get("link") or ""
    match = _POST_LINK.search(link)
    if not match:
        return None
    heading = item.get("title") or ""
    raw_name = re.split(r"\s+(?:on LinkedIn|posted on|[|–—-])\s*", heading, maxsplit=1)[0]
    name = clean_name(raw_name)
    if not name:
        return None
    text = f"{heading} {item.get('snippet') or ''}"
    if company.lower() not in text.lower() or not re.search(r"\bhiring\b|join (my|our) team|open role", text, re.I):
        return None
    return Candidate(name=name, linkedin_url=f"https://www.linkedin.com/in/{match.group(1)}",
                     found_via="hiring_post", hiring=True,
                     note=f"post: {' '.join((item.get('snippet') or '').split())[:220]}")
