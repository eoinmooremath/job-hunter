"""Lead briefs: a short, cited note on one contact, so a first email can open with something real.

The research is automated (`research`), from public professional sources only; the runbook in
`agents/lead-researcher.md` has an agent check and finish the brief. This module is the plumbing:

- `card` gives the agent what the contact finder stored about one contact, where to write the
  brief, and which of your own files to compare against;
- `check` reads a finished brief and lists what is wrong with it (an opener with no source, a
  citation missing from the sources list, something that looks like a phone number or a personal
  address);
- `show` gives the letter-drafting step the parts it needs: identity, openers with their sources,
  common ground and style notes.

Briefs live in `data/leads/<contact id>-<name>.md` (git-ignored, with the rest of `data/`). The
same person found for two jobs has two contact rows; one brief serves both, found through either id.

Run it as `uv run python -m job_hunter.leads <command>`. It only ever reads the database.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import unicodedata
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

import yaml

DEFAULT_DB = "data/job_hunter.db"

# The sections every brief has, in order. `check` reports any that are missing.
SECTIONS = (
    "Who they are",
    "The company",                     # required only by the strict check: older briefs lack it
    "What they have made or said in public",
    "Common ground",
    "Communication style",
    "Openers",
    "Uncertain or left out",
    "Sources",
)
IDENTITY_LEVELS = ("confirmed", "likely", "unconfirmed")

_CITATION = re.compile(r"\[(S\d+)\]")
_SOURCE_LINE = re.compile(r"^\s*(?:[-*]\s*)?\[(S\d+)\]\s*(\S+)\s*(.*)$")
_LIST_ITEM = re.compile(r"^\s*(?:\d+[.)]|[-*])\s+(.*)$")
# Things that must never be in a brief: a phone number or any email address. The contact's work
# address is already in the database; a brief has no reason to repeat it.
_PHONE = re.compile(r"(?<![\w/.-])(?:\+?\d{1,2}[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?![\w/-])")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


# ---- names and paths ---------------------------------------------------------------------


def slugify(name: str) -> str:
    """'Zoë O'Brien-Smith' -> 'zoe-obrien-smith'. Never empty."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    ascii_name = ascii_name.replace("'", "").replace("’", "")
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")
    return slug or "contact"


def brief_filename(contact_id: int, name: str) -> str:
    return f"{contact_id}-{slugify(name)}.md"


def leads_dir_for(db_path: str | Path) -> Path:
    """Briefs sit next to the drafts: `<folder holding the database>/leads`."""
    return Path(db_path).parent / "leads"


def find_brief_file(leads_dir: Path, contact_id: int) -> Path | None:
    """The brief written for exactly this contact id, if there is one."""
    if not leads_dir.is_dir():
        return None
    # Only "<id>-<name>.md": side files such as "<id>-<name>.auto.md" are not the brief.
    pattern = re.compile(rf"{contact_id}-[a-z0-9-]+\.md")
    matches = sorted(p for p in leads_dir.glob(f"{contact_id}-*.md") if pattern.fullmatch(p.name))
    return matches[0] if matches else None


# ---- the database (read only) ------------------------------------------------------------


def open_db(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(f"No database at {path}.")
    conn = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _contact_row(conn: sqlite3.Connection, contact_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT c.*, j.company, j.title AS job_title, j.team AS job_team, j.location AS job_location, "
        "j.url AS job_url, j.company_domain, j.description AS job_description "
        "FROM contacts c JOIN jobs j ON j.id = c.job_id WHERE c.id = ?",
        (contact_id,),
    ).fetchone()


def same_person_ids(conn: sqlite3.Connection, contact_id: int) -> list[int]:
    """Every contact row for the same person: same LinkedIn URL, or same name at the same company
    when no URL was stored. The contact itself comes first."""
    row = _contact_row(conn, contact_id)
    if row is None:
        return []
    url = (row["linkedin_url"] or "").strip().rstrip("/").lower()
    if url:
        others = conn.execute(
            "SELECT id FROM contacts WHERE rtrim(lower(trim(linkedin_url)), '/') = ? AND id != ? ORDER BY id",
            (url, contact_id),
        ).fetchall()
    else:
        others = conn.execute(
            "SELECT c.id FROM contacts c JOIN jobs j ON j.id = c.job_id "
            "WHERE lower(c.name) = lower(?) AND lower(j.company) = lower(?) AND c.id != ? ORDER BY c.id",
            (row["name"], row["company"], contact_id),
        ).fetchall()
    return [contact_id] + [r["id"] for r in others]


def find_brief(conn: sqlite3.Connection, leads_dir: Path, contact_id: int) -> Path | None:
    """The brief for this contact, or for the same person found under another contact id."""
    for cid in same_person_ids(conn, contact_id) or [contact_id]:
        path = find_brief_file(leads_dir, cid)
        if path:
            return path
    return None


def your_material(data_dir: Path) -> list[str]:
    """Your own files the agent compares against, as paths relative to the project."""
    found: list[Path] = []
    resumes = data_dir / "resumes"
    if resumes.is_dir():
        found += sorted(resumes.rglob("*.md"))
    for name in ("experience.yaml", "master_resume.md"):
        if (data_dir / name).exists():
            found.append(data_dir / name)
    return [p.as_posix() for p in found]


FREE_MAIL = {"gmail.com", "googlemail.com", "yahoo.com", "outlook.com", "hotmail.com", "live.com", "icloud.com",
             "me.com", "aol.com", "proton.me", "protonmail.com", "gmx.com", "mail.com"}


def _work_domain(address: str) -> str:
    """The domain of a work address (the company's website, usually); blank for free mail."""
    host = (address or "").rpartition("@")[2].strip().lower()
    return "" if not host or host in FREE_MAIL else host


def contact_card(conn: sqlite3.Connection, contact_id: int, db_path: str | Path = DEFAULT_DB) -> dict:
    """What the agent needs to start: who, where they work, why they were picked, where the brief goes."""
    row = _contact_row(conn, contact_id)
    if row is None:
        raise KeyError(f"No contact {contact_id}.")
    leads_dir = leads_dir_for(db_path)
    ids = same_person_ids(conn, contact_id)
    other_jobs = [
        {"contact_id": r["id"], "job_id": r["job_id"], "job_title": r["job_title"]}
        for r in (_contact_row(conn, cid) for cid in ids[1:]) if r is not None
    ]
    existing = find_brief(conn, leads_dir, contact_id)
    analysis = conn.execute("SELECT resume FROM job_analysis WHERE job_id = ?", (row["job_id"],)).fetchone()
    return {
        "contact_id": row["id"],
        "name": row["name"],
        # The stored title comes from a search snippet and is sometimes a place, not a title.
        "stored_title": row["title"],
        "role": row["role"],
        "linkedin_url": row["linkedin_url"],
        "found_via": row["found_via"],
        "why_picked": row["rank_reason"],
        "do_not_contact": bool(row["do_not_contact"]),
        "company": row["company"],
        "company_domain": row["company_domain"] or _work_domain(row["email"]),
        "job": {
            "id": row["job_id"], "title": row["job_title"], "team": row["job_team"],
            "location": row["job_location"], "url": row["job_url"],
            "about": (row["job_description"] or "")[:3000],
            "resume": analysis["resume"] if analysis else "",
        },
        "same_person_other_jobs": other_jobs,
        "brief_path": (existing or leads_dir / brief_filename(row["id"], row["name"])).as_posix(),
        "brief_exists": existing is not None,
        "your_material": your_material(Path(db_path).parent),
    }


# ---- reading a brief ---------------------------------------------------------------------


@dataclass
class Brief:
    meta: dict
    sections: dict[str, str]               # heading -> body, in file order
    sources: dict[str, str]                # "S1" -> URL
    openers: list[str] = field(default_factory=list)
    path: str = ""

    def section(self, name: str) -> str:
        """The body of the section whose heading starts with `name` (case ignored)."""
        for heading, body in self.sections.items():
            if heading.lower().startswith(name.lower()):
                return body
        return ""


def parse_brief(text: str, path: str = "") -> Brief:
    meta: dict = {}
    body = text
    if text.startswith("---"):
        parts = text.split("\n---", 2)
        if len(parts) >= 2:
            loaded = yaml.safe_load(parts[0].lstrip("-").strip() or "{}")
            meta = loaded if isinstance(loaded, dict) else {}
            body = parts[1].split("\n", 1)[1] if "\n" in parts[1] else ""
            if len(parts) == 3:
                body = body + "\n---" + parts[2]
    sections: dict[str, str] = {}
    heading = None
    lines: list[str] = []
    for line in body.splitlines():
        if line.startswith("## "):
            if heading is not None:
                sections[heading] = "\n".join(lines).strip()
            heading, lines = line[3:].strip(), []
        elif heading is not None:
            lines.append(line)
    if heading is not None:
        sections[heading] = "\n".join(lines).strip()
    brief = Brief(meta=meta, sections=sections, sources={}, path=path)
    for line in brief.section("Sources").splitlines():
        match = _SOURCE_LINE.match(line)
        if match:
            brief.sources[match.group(1)] = match.group(2).strip("<>")
    for line in brief.section("Openers").splitlines():
        match = _LIST_ITEM.match(line)
        if match and match.group(1).strip():
            brief.openers.append(match.group(1).strip())
    return brief


def read_brief(path: Path) -> Brief:
    return parse_brief(path.read_text(encoding="utf-8"), path=path.as_posix())


def check_brief(brief: Brief, strict: bool = False) -> list[str]:
    """Problems that must be fixed before a brief is used. An empty list means it passes.

    `strict` also wants the company section, which briefs written before it existed do not have; the
    `check` and `research` commands use it, the letter-drafting step does not."""
    problems: list[str] = []
    for key in ("contact_id", "name", "company", "identity"):
        if not brief.meta.get(key):
            problems.append(f"front matter has no '{key}'")
    identity = str(brief.meta.get("identity", "")).lower()
    if identity and identity not in IDENTITY_LEVELS:
        problems.append(f"identity is '{identity}'; use one of {', '.join(IDENTITY_LEVELS)}")
    for name in SECTIONS:
        if name == "The company" and not strict:
            continue
        if not any(h.lower().startswith(name.lower()) for h in brief.sections):
            problems.append(f"no '## {name}' section")
    if not brief.sources:
        problems.append("the sources list is empty or not in the form '[S1] https://...'")
    for sid, url in brief.sources.items():
        if not url.startswith(("http://", "https://")):
            problems.append(f"source {sid} is not a URL: {url}")
    body_text = "\n".join(b for h, b in brief.sections.items() if not h.lower().startswith("sources"))
    cited = set(_CITATION.findall(body_text))
    for sid in sorted(cited - set(brief.sources), key=lambda s: int(s[1:])):
        problems.append(f"{sid} is cited but not in the sources list")
    if not 2 <= len(brief.openers) <= 4:
        problems.append(f"{len(brief.openers)} openers; write 2 to 4")
    for i, opener in enumerate(brief.openers, 1):
        if not _CITATION.search(opener):
            problems.append(f"opener {i} cites no source")
    for heading, text in brief.sections.items():
        if heading.lower().startswith("sources"):
            continue
        for line in text.splitlines():
            if _CITATION.search(line) is None and line.strip().startswith(("- ", "* ")) \
                    and not heading.lower().startswith(("uncertain", "openers")):
                problems.append(f"'{heading}': a point with no source: {line.strip()[:80]}")
    full = "\n".join(brief.sections.values())
    if _PHONE.search(full):
        problems.append("something that looks like a phone number; take it out")
    if _EMAIL.search(full):
        problems.append("an email address; briefs carry none (the work address is in the database)")
    return problems


def for_drafting(brief: Brief) -> str:
    """The parts a letter needs, with each opener's sources spelled out, as plain text."""
    out = [
        f"Lead brief for {brief.meta.get('name', '?')} ({brief.meta.get('company', '?')}), "
        f"identity {brief.meta.get('identity', '?')}, researched {brief.meta.get('researched', '?')}.",
        f"File: {brief.path}",
        "",
        "Openers (each tied to a cited, public fact; use at most one, in your own words):",
    ]
    for i, opener in enumerate(brief.openers, 1):
        urls = [brief.sources.get(s, f"{s}?") for s in dict.fromkeys(_CITATION.findall(opener))]
        out.append(f"{i}. {opener}")
        out += [f"   source: {u}" for u in urls]
    for name in ("The company", "Common ground", "Communication style"):
        text = brief.section(name)
        if text:
            out += ["", f"{name}:", text]
    caveats = brief.section("Uncertain")
    if caveats:
        out += ["", "Do not use (uncertain or left out):", caveats]
    return "\n".join(out)


def brief_json(brief: Brief) -> dict:
    return {
        "path": brief.path,
        "meta": brief.meta,
        "openers": [
            {"text": o, "sources": [brief.sources.get(s, "") for s in dict.fromkeys(_CITATION.findall(o))]}
            for o in brief.openers
        ],
        "company": brief.section("The company"),
        "common_ground": brief.section("Common ground"),
        "communication_style": brief.section("Communication style"),
        "uncertain": brief.section("Uncertain"),
        "sources": brief.sources,
    }


# ---- command line ------------------------------------------------------------------------


def _cmd_card(args) -> int:
    with closing(open_db(args.db)) as conn:
        try:
            card = contact_card(conn, args.contact_id, args.db)
        except KeyError as exc:
            print(exc.args[0])
            return 1
    print(json.dumps(card, indent=2, ensure_ascii=False, default=str))
    if card["do_not_contact"]:
        print("This contact is marked do-not-contact: do not research them.", file=sys.stderr)
        return 2
    return 0


def _resolve(args) -> Path | None:
    target = str(args.target)
    if not target.isdigit():
        path = Path(target)
        return path if path.exists() else None
    with closing(open_db(args.db)) as conn:
        return find_brief(conn, leads_dir_for(args.db), int(target))


def _cmd_show(args) -> int:
    path = _resolve(args)
    if path is None:
        print(f"No lead brief for {args.target} in {leads_dir_for(args.db).as_posix()}.")
        return 1
    brief = read_brief(path)
    print(json.dumps(brief_json(brief), indent=2, ensure_ascii=False, default=str) if args.json else for_drafting(brief))
    return 0


def _cmd_check(args) -> int:
    path = _resolve(args)
    if path is None:
        print(f"No lead brief for {args.target}.")
        return 1
    problems = check_brief(read_brief(path), strict=True)
    if not problems:
        print(f"{path.as_posix()}: passes.")
        return 0
    print(f"{path.as_posix()}: {len(problems)} to fix")
    for problem in problems:
        print(f"  - {problem}")
    return 1


def _cmd_list(args) -> int:
    leads_dir = leads_dir_for(args.db)
    with closing(open_db(args.db)) as conn:
        sql = ("SELECT c.id, c.name, c.role, c.do_not_contact, j.id AS job_id, j.company, j.title AS job_title "
               "FROM contacts c JOIN jobs j ON j.id = c.job_id")
        params: tuple = ()
        if args.job is not None:
            sql += " WHERE j.id = ?"
            params = (args.job,)
        rows = conn.execute(sql + " ORDER BY j.id, c.rank_score DESC", params).fetchall()
        for row in rows:
            path = find_brief(conn, leads_dir, row["id"])
            mark = "do-not-contact" if row["do_not_contact"] else (path.name if path else "-")
            print(f"{row['id']:>4}  job {row['job_id']:<4} {row['name'][:24]:<24} {row['role'][:14]:<14} "
                  f"{row['company'][:16]:<16} {mark}")
    return 0


def _existing_method(path: Path) -> str:
    try:
        return str(read_brief(path).meta.get("method", ""))
    except (OSError, yaml.YAMLError):
        return ""


def _cmd_research(args) -> int:
    """Gather (or reuse) the material on one contact, then have the local model write the brief."""
    from dotenv import dotenv_values

    from . import research
    from .config import load_config
    from .db import Database
    from .http import new_client
    from .llm import build_backend

    with closing(open_db(args.db)) as conn:
        try:
            card = contact_card(conn, args.contact_id, args.db)
        except KeyError as exc:
            print(exc.args[0])
            return 1
    if card["do_not_contact"]:
        print(f"{card['name']} is marked do-not-contact: not researched.")
        return 2
    config_data = yaml.safe_load(Path(args.config).read_text(encoding="utf-8")) if Path(args.config).exists() else {}
    settings = research.ResearchSettings.from_yaml((config_data or {}).get("research"))
    leads_dir = leads_dir_for(args.db)
    leads_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(brief_filename(card["contact_id"], card["name"])).stem
    cache = leads_dir / f"{stem}.sources.json"

    if cache.exists() and not args.refresh:
        dossier = research.Dossier.from_json(cache.read_text(encoding="utf-8"))
        dossier.card = card  # the stored contact may have changed since; the material has not
        print(f"Using what was gathered on {dossier.gathered} ({cache.as_posix()}); --refresh gathers again.")
        with new_client() as client:  # free sources only: the posting, the front page, Google News
            if research.add_company_research(dossier, client, settings):
                cache.write_text(dossier.to_json(), encoding="utf-8")
                print("Added the company part (website, posting, news), which this material did not have yet.")
    else:
        env = {**dotenv_values(".env"), **os.environ}
        db = Database(args.db)

        def usage(service: str, action: str, credits: float) -> None:
            db.log_usage(service, action, credits, card["job"]["id"])

        print(f"Gathering public material on {card['name']} ({card['company']})...")
        try:
            with new_client() as client:
                dossier = research.gather(card, client, env, settings, on_usage=usage)
        finally:
            db.close()
        cache.write_text(dossier.to_json(), encoding="utf-8")
        found = len(dossier.cited())
        print(f"{found} usable items, {len(dossier.items) - found} set aside as maybe someone else; "
              f"identity {dossier.identity}. Saved to {cache.as_posix()}.")
    for note in dossier.notes:
        print(f"  note: {note}")
    if args.gather_only:
        return 0

    config = load_config(args.config)
    model = settings.model or config.llm.draft_model or config.llm.parse_model
    print(f"Writing the brief with {model}...")
    text, problems = research.write_brief(dossier, build_backend(config.llm), model, Path("."), settings)
    target = Path(args.out) if args.out else Path(card["brief_path"])
    if not args.out and target.exists() and not _existing_method(target).startswith("automated") and not args.force:
        target = target.with_name(f"{stem}.auto.md")
        print(f"A brief written another way is already at {card['brief_path']}; keeping it (--force replaces it).")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    print(f"Wrote {target.as_posix()}.")
    for problem in problems:
        print(f"  {problem}")
    issues = check_brief(parse_brief(text, target.as_posix()), strict=True)
    if issues:
        print("Check before using it:")
        for issue in issues:
            print(f"  - {issue}")
        return 1
    print("It passes the brief check. Read it before using it in a letter.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m job_hunter.leads", description=__doc__.split("\n")[0])
    parser.add_argument("--db", default=DEFAULT_DB, help=f"the database (default {DEFAULT_DB})")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("card", help="what the researcher needs about one contact, as JSON")
    p.add_argument("contact_id", type=int)
    p = sub.add_parser("show", help="a contact's brief, as the letter-drafting step uses it")
    p.add_argument("target", help="a contact id or a brief's path")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("check", help="list what is wrong with a brief")
    p.add_argument("target", help="a contact id or a brief's path")
    p = sub.add_parser("list", help="contacts and whether each has a brief")
    p.add_argument("--job", type=int)
    p = sub.add_parser("research", help="gather public material through APIs and write the brief with the local model")
    p.add_argument("contact_id", type=int)
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--refresh", action="store_true", help="gather again instead of reusing saved material (costs credits)")
    p.add_argument("--gather-only", action="store_true", help="gather and save the material; do not write the brief")
    p.add_argument("--out", help="write the brief here instead of data/leads/<id>-<name>.md")
    p.add_argument("--force", action="store_true", help="replace a brief that was written by hand")
    args = parser.parse_args(argv)
    try:
        return {"card": _cmd_card, "show": _cmd_show, "check": _cmd_check, "list": _cmd_list,
                "research": _cmd_research}[args.command](args)
    except FileNotFoundError as exc:
        print(exc)
        return 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
