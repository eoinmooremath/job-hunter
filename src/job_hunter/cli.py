"""Command line: job-hunter <command>. Run `job-hunter --help` for the list."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import textwrap
from pathlib import Path

from dotenv import load_dotenv

from . import analyze as analyze_step
from . import contacts as contact_step
from . import drafting
from . import fit
from .config import Config, load_config
from .db import Database
from .http import new_client
from .hunter import Hunter
from .ingest import ingest
from .llm import LLMError, build_analyst, build_backend
from .rocketreach import RocketReach
from .search import SerpApi
from .skills import check_links, load_skills, load_sources


def _clip(value: str, width: int) -> str:
    value = " ".join((value or "").split())
    return value if len(value) <= width else value[: width - 1] + "…"


def cmd_init(args) -> int:
    config_path = Path(args.config)
    if config_path.exists():
        print(f"{config_path} already exists; leaving it alone.")
    elif Path("config.example.yaml").exists():
        shutil.copy("config.example.yaml", config_path)
        print(f"Created {config_path} from config.example.yaml.")
    else:
        print("config.example.yaml not found here; run this from the project folder.")
        return 1
    config = load_config(config_path)
    Database(config.database).close()
    print(f"Database ready at {config.database}.")
    missing = [p.path for p in config.resume_profiles() if not p.read()]
    if missing:
        print("Next: save your resume at " + ", ".join(missing) + " so roles can be scored against it.")
    return 0


def cmd_ingest(args, config: Config, db: Database) -> int:
    with new_client() as client:
        report = ingest(db, config, client, os.environ, only=set(args.only) if args.only else None)
    print(f"\n{report.fetched} postings fetched, {report.kept} matched your filters, {report.new} new.")
    if report.boards_discovered:
        print(f"{report.boards_discovered} company job boards added to the watch list.")
    for error in report.errors:
        print(f"  problem: {error}")
    return 0


def cmd_analyze(args, config: Config, db: Database) -> int:
    for profile in config.resume_profiles():
        if not profile.read():
            print(f"No resume at {profile.path}: postings it applies to will be read but not scored for fit.")
    try:
        skills = load_skills(config.skills_path)
    except ValueError as exc:
        print(f"Your skills list has a problem: {exc}")
        return 1
    if skills:
        problems = check_links(skills, _skill_sources(config)).problems
        if problems:
            print(f"Note: your skills list has {len(problems)} problem(s), such as links not found in any "
                  "resume. Run `job-hunter skills` to see them.")
    analyst = build_analyst(config.llm, skills)
    basis = f"your skills list ({len(skills)} skills in {config.skills_path})" if skills else "resume quotes"
    print(f"Reading postings with {analyst.parse_model} and scoring fit from {basis} with {analyst.fit_model} "
          f"({config.llm.provider}).")
    try:
        done, failed = analyze_step.analyze_jobs(db, analyst, config, args.limit, rescore=args.rescore)
    except LLMError as exc:
        print(f"Stopped: {exc}")
        return 1
    print(f"\n{done} postings scored" + (f", {failed} failed." if failed else "."))
    return 0


def _skill_sources(config: Config) -> dict[str, str]:
    fallback = {profile.name: profile.path for profile in config.resume_profiles()}
    return load_sources(config.skills_path, fallback)


def cmd_skills(args, config: Config, db: Database) -> int:
    """Print the skills list as a tree and check every link against the resumes."""
    try:
        skills = load_skills(config.skills_path)
    except ValueError as exc:
        print(f"Your skills list has a problem: {exc}")
        return 1
    if not skills:
        print(f"No skills list at {config.skills_path}: fit is scored from resume quotes.")
        return 0
    sources = _skill_sources(config)
    report = check_links(skills, sources)
    links = sum(len(s.links) for s in skills)
    print(f"{config.skills_path}: {len(skills)} skills, {links} resume links.")
    print("Resumes: " + ", ".join(f"{name} ({path})" for name, path in sources.items()))
    print("An indented skill is part of the one above it: its years are inside that skill's, not extra.")

    children: dict[str, list] = {}
    for skill in skills:
        children.setdefault(skill.part_of, []).append(skill)

    def show(skill, depth: int) -> None:
        pad = "    " * depth
        years = f", {skill.years:g} year{'' if skill.years == 1 else 's'}" if skill.years else ""
        print(f"\n{pad}{skill.id}: {skill.name}")
        print(f"{pad}  {skill.level}{years}  [areas: {', '.join(skill.areas)}]"
              + (f"  part of {skill.part_of}" if skill.part_of else ""))
        if skill.note and not args.short:
            print(textwrap.fill(skill.note, width=100, initial_indent=f"{pad}  note: ",
                                subsequent_indent=f"{pad}        "))
        if not args.short:
            for index, link in enumerate(skill.links):
                where = report.found.get((skill.id, index)) or []
                share = f", {link.years:g} years" if link.years is not None else ""
                found = ", ".join(where) if where else "NOT FOUND in any resume"
                print(f"{pad}  - {link.what or 'resume line'}{share}  [{found}]")
                print(f"{pad}    \"{link.quote}\"")
        for child in children.get(skill.id, []):
            show(child, depth + 1)

    for skill in children.get("", []):
        show(skill, 0)
    if report.problems:
        print(f"\n{len(report.problems)} problem(s):")
        for problem in report.problems:
            print(f"  - {problem}")
        return 1
    print(f"\nAll {links} links were found in your resumes.")
    return 0


def cmd_jobs(args, config: Config, db: Database) -> int:
    rows = db.list_jobs(min_score=args.min_score, status=args.status, limit=args.limit)
    if not rows:
        print("No jobs match.")
        return 0
    print("Ordered by priority: the fit score, less up to 20 points once a posting is over a week old.")
    print(f"{'id':>5}  {'pri':>3}  {'fit':>3}  {'age':>4}  {'resume':<13}  {'company':<18}  {'title':<44}  "
          f"{'location':<20}  {'status':<14}  sources")
    for row in rows:
        fit = "" if row["fit_score"] is None else str(row["fit_score"])
        priority = "" if row["priority"] is None else str(row["priority"])
        age = f"{row['age_days']}d" if row["age_days"] is not None else ""
        print(
            f"{row['id']:>5}  {priority:>3}  {fit:>3}  {age:>4}  {_clip(row['resume'] or '', 13):<13}  {_clip(row['company'], 18):<18}  "
            f"{_clip(row['title'], 44):<44}  {_clip(row['location'], 20):<20}  {row['status']:<14}  {row['sources'] or ''}"
        )
    return 0


def _print_fit(analysis, score: int | None, resume_name: str) -> None:
    """The requirement checklist behind a job's fit score."""
    if not analysis.checks:
        if score is None:
            print("\nNot scored for fit.")
        else:
            print(f"\nFit: {score}, the model's own estimate from before scores were counted from a checklist. "
                  "Run `job-hunter analyze --rescore` to replace it.")
        return
    shown = "not scored" if score is None else f"{score} of 100"
    print(f"\nFit: {shown} against the {resume_name} resume ({fit.tally(analysis.checks)})")
    for required, heading in ((True, f"Required (weight {fit.MUST_WEIGHT} each)"),
                              (False, f"Preferred (weight {fit.NICE_WEIGHT} each)")):
        group = [check for check in analysis.checks if check.required == required]
        if not group:
            continue
        print(f"\n{heading}:")
        for check in group:
            print(f"  {'[' + check.verdict + ']':<9} {check.requirement}")
            if check.skill:
                print(f"            skill: {check.skill}")
            if check.evidence:
                print(f"            resume: \"{check.evidence}\"")
            if check.note:
                print(f"            {check.note}")


def cmd_show(args, config: Config, db: Database) -> int:
    job = db.job(args.job_id)
    if job is None:
        print(f"No job with id {args.job_id}.")
        return 1
    print(f"{job['title']} at {job['company']}")
    print(f"{job['location'] or 'location not stated'} | posted {job['posted_at'] or 'unknown'} | {job['status']}")
    print(job["apply_url"] or job["url"])
    analysis = db.analysis(job["id"])
    if analysis is None:
        print("\nNot analysed yet.")
        return 0
    print(f"\n{analysis.summary}")
    lists = [
        ("Responsibilities", analysis.responsibilities),
        ("Likely hiring manager titles", analysis.hiring_manager_titles),
        ("Likely recruiter titles", analysis.recruiter_titles),
    ]
    if not analysis.checks:  # with a checklist, the requirements are shown there instead
        lists[1:1] = [("Must have", analysis.must_haves), ("Nice to have", analysis.nice_to_haves)]
    for heading, items in lists:
        if items:
            print(f"\n{heading}:")
            for item in items:
                print(f"  - {item}")
    _print_fit(analysis, db.analysis_score(job["id"]), db.analysis_resume(job["id"]))
    for contact in db.contacts(job["id"]):
        flag = " (do not contact)" if contact["do_not_contact"] else ""
        print(f"\nContact: {contact['name']}, {contact['title']} [{contact['role']}]{flag}")
        print(f"  {contact['email'] or 'no address'} ({contact['email_status'] or 'unchecked'}, via {contact['email_source'] or '-'})")
        print(f"  {contact['rank_reason']}")
    return 0


PROFILE_BATCH = 2  # LinkedIn profiles per Apify run (see profile_reader)


def profile_reader(client, db: Database, config: Config):
    """LinkedIn URLs -> raw profiles in one Apify run, or None without APIFY_TOKEN or with lookups off."""
    import time

    from .research import PROFILE_MODE, ResearchSettings, _apify_run

    token = os.environ.get("APIFY_TOKEN", "")
    if not token or not config.contacts.profile_lookup:
        return None
    raw_research = config.model_extra.get("research") if getattr(config, "model_extra", None) else None
    actor = ResearchSettings.from_yaml(raw_research if isinstance(raw_research, dict) else None).profile_actor

    def read(urls: list[str]) -> list[dict]:
        # Small runs: on Apify's free plan this actor stops a run after a few profiles
        # ("free user item limit exceeded"), so 24 URLs in one run return only one profile.
        items: list[dict] = []
        for start in range(0, len(urls), PROFILE_BATCH):
            batch = urls[start:start + PROFILE_BATCH]
            got = _apify_run(client, token, actor, {"profileScraperMode": PROFILE_MODE, "urls": batch}, time.sleep)
            db.log_usage("apify", "linkedin_profile", round(0.004 * max(1, len(got)), 3))
            items += got
        return items

    return read


def cmd_contacts(args, config: Config, db: Database) -> int:
    if args.recheck:
        from .people import RELATION_LABELS, recheck_contacts

        rows = db.contacts(args.job)
        if not rows:
            print("No contacts to re-check.")
            return 0
        with new_client() as client:
            reader = profile_reader(client, db, config)
            print(f"Re-checking {len(rows)} contacts" + (" with their LinkedIn profiles" if reader else
                  " from stored titles only (set APIFY_TOKEN to read profiles)") + ".")
            counts = recheck_contacts(db, rows, reader)
        print("\n" + ", ".join(f"{RELATION_LABELS[k]}: {v}" for k, v in sorted(counts.items())))
        return 0
    serp_key = os.environ.get("SERPAPI_KEY", "")
    rr_key, hunter_key = os.environ.get("ROCKETREACH_API_KEY", ""), os.environ.get("HUNTER_API_KEY", "")
    if not (hunter_key or rr_key):
        print("Set HUNTER_API_KEY in .env first: it turns a name into a work address.")
        return 1
    if not (serp_key or rr_key):
        print("No SERPAPI_KEY: asking Hunter who it knows at each company, which costs more credits "
              "and finds fewer specific people.")
    if not hunter_key:
        print("No HUNTER_API_KEY: every address will cost a RocketReach lookup and none will be verified.")
    finders = [name for name, key in (("web search", serp_key), ("RocketReach", rr_key)) if key] or ["Hunter"]
    print(f"Finding people with {' + '.join(finders)}; ranking with {config.llm.rank_model or config.llm.parse_model}.")
    analyst = build_analyst(config.llm)
    with new_client() as client:
        web = SerpApi(client, serp_key, lambda a, c: db.log_usage("serpapi", a, c)) if serp_key else None
        rocketreach = RocketReach(client, rr_key, lambda a, c: db.log_usage("rocketreach", a, c)) if rr_key else None
        hunter = Hunter(client, hunter_key, lambda a, c: db.log_usage("hunter", a, c)) if hunter_key else None
        profiles = profile_reader(client, db, config)
        if profiles is None:
            print("Titles come from search results only (set APIFY_TOKEN to read LinkedIn profiles).")
        report = contact_step.find_contacts(db, config.contacts, analyst, rocketreach, hunter,
                                            job_id=args.job, limit=args.limit, web=web, profiles=profiles)
    print(f"\n{report.jobs} jobs processed, {report.contacts} contacts with a usable address, "
          f"{report.lookups} RocketReach lookups used.")
    for note in report.notes:
        print(f"  note: {note}")
    return 0


def cmd_people(args, config: Config, db: Database) -> int:
    rows = db.contacts(args.job)
    if not rows:
        print("No contacts yet.")
        return 0
    for row in rows:
        flag = "  DO NOT CONTACT" if row["do_not_contact"] else ""
        print(f"#{row['job_id']} {_clip(row['company'], 18):<18} {_clip(row['name'], 24):<24} "
              f"{_clip(row['title'], 34):<34} {row['email'] or '-':<34} {row['email_status'] or '-'}{flag}")
    return 0


def cmd_draft(args, config: Config, db: Database) -> int:
    if not any(p.read() for p in config.resume_profiles()):
        paths = ", ".join(p.path for p in config.resume_profiles())
        print(f"Save your resume at {paths} first: every claim in an email is checked against it.")
        return 1
    if not config.sender.name:
        print("Fill in the sender section of config.yaml first (at least your name).")
        return 1
    model = config.llm.draft_model or config.llm.parse_model
    if not config.llm.draft_model:
        print(f"llm.draft_model is not set, so {model} will write. It was chosen for parsing, not prose.")
    drafter = drafting.Drafter(build_backend(config.llm), model, config.sender, config.outreach)
    report = drafting.create_drafts(db, config, drafter, job_id=args.job, limit=args.limit)
    print(f"\n{report.created} drafts written, {report.with_warnings} with something to check"
          + (f", {report.failed} failed." if report.failed else "."))
    for note in report.notes:
        print(f"  note: {note}")
    if report.created:
        print(f"Read and edit them in {config.drafts_dir}, then `job-hunter approve <id>`. Nothing is sent.")
    elif not report.notes:
        print("No contacts are waiting for a draft. Run `job-hunter contacts` first.")
    return 0


def cmd_fill(args, config: Config, db: Database) -> int:
    """Open a packet's real form in a visible browser, filled in, with a panel of what was filled."""
    from .applying import browser

    db.close()  # the browser step opens its own connection and may stay open for a long time
    argv = [str(args.id), "--db", str(config.database), "--config", str(args.config), "--browser", args.browser]
    if args.no_model:
        argv.append("--no-model")
    print("Opening the real form in a new browser window. Nothing will be submitted: check it, answer what is "
          "left, and press Submit yourself. Close the window when you are done.")
    return browser.main(argv)


def cmd_redraft(args, config: Config, db: Database) -> int:
    model = config.llm.draft_model or config.llm.parse_model
    drafter = drafting.Drafter(build_backend(config.llm), model, config.sender, config.outreach)
    ids = list(args.ids)
    if args.job is not None:
        ids += [r["id"] for r in db.emails_for_job(args.job) if r["status"] == "draft"]
    if not ids:
        print("Give draft ids, or --job with drafts waiting for review.")
        return 1
    print(f"Rewriting {len(ids)} draft{'s' if len(ids) != 1 else ''} with {model}. Nothing is sent.")
    failed = 0
    for email_id in dict.fromkeys(ids):
        try:
            drafting.redraft(db, config, drafter, email_id)
        except (ValueError, LLMError) as exc:
            failed += 1
            print(f"  draft {email_id}: {exc}")
    return 1 if failed else 0


def cmd_drafts(args, config: Config, db: Database) -> int:
    rows = db.emails(args.status)
    if not rows:
        print("No drafts yet.")
        return 0
    print(f"{'id':>4}  {'status':<9} {'variant':<17} {'to':<24} {'company':<16} {'check':>5}  file")
    for row in rows:
        checks = len(json.loads(row["warnings"]))
        print(f"{row['id']:>4}  {row['status']:<9} {row['variant']:<17} {_clip(row['contact_name'], 24):<24} "
              f"{_clip(row['company'], 16):<16} {checks or '':>5}  {row['file_path']}")
    return 0


def cmd_approve(args, config: Config, db: Database) -> int:
    try:
        subject, body = drafting.approve(db, args.email_id, checked=args.checked)
    except drafting.NeedsCheck as exc:
        print(f"Draft {args.email_id} has points to check first:")
        for warning in exc.warnings:
            print(f"  - {warning}")
        print("Fix the text in the draft file if needed, then approve again with --checked.")
        return 1
    except ValueError as exc:
        print(f"Not approved: {exc}")
        return 1
    print(f"Approved draft {args.email_id}: \"{subject}\" ({len(body.split())} words). It has not been sent.")
    return 0


def cmd_reject(args, config: Config, db: Database) -> int:
    try:
        drafting.reject(db, args.email_id)
    except ValueError as exc:
        print(f"Not rejected: {exc}")
        return 1
    print(f"Rejected draft {args.email_id}. That contact will not be drafted again.")
    return 0


def cmd_apply(args, config: Config, db: Database) -> int:
    from .applying import packets
    from .applying.fill import AnswerWriter
    from .applying.forms import FormError
    from .applying.profile import load_applicant

    try:
        applicant = load_applicant(config.applicant_path)
    except (FileNotFoundError, ValueError) as exc:
        print(exc)
        return 1
    writer = None
    if not args.no_model:
        model = config.llm.draft_model or config.llm.parse_model
        writer = AnswerWriter(build_backend(config.llm), model, temperature=min(config.outreach.temperature, 0.4))
    with new_client() as client:
        try:
            job_id = int(args.target) if args.target.isdigit() else packets.add_job_from_url(db, client, args.target)
            app_id, packet = packets.build_packet(db, config, applicant, job_id, client, writer, rebuild=args.rebuild)
        except (FormError, ValueError) as exc:
            print(f"No packet: {exc}")
            return 1
        except LLMError as exc:
            print(f"Stopped: {exc}")
            return 1
    row = db.application(app_id)
    print(f"Application packet {app_id} for job {job_id}, {packet.company}: {packet.job_title}")
    print(f"  {packets.packet_summary(packet)}")
    for answer in packet.needs_you():
        print(f"  needs you: {_clip(answer.field.label, 70)}" + (" (required)" if answer.field.required else ""))
    warnings = packet.all_warnings()
    for warning in warnings:
        print(f"  check: {_clip(warning, 110)}")
    print(f"Review, edit and approve it on the dashboard (`job-hunter serve`): /applications/{app_id}")
    print(f"A copy for your records: {row['file_path']}")
    print(f"Nothing has been submitted. You submit it yourself at {packet.apply_url}")
    return 0


def cmd_add(args, config: Config, db: Database) -> int:
    from .applying import packets
    from .applying.forms import FormError

    with new_client() as client:
        try:
            job_id = packets.add_job_from_url(db, client, args.url)
        except FormError as exc:
            print(exc)
            return 1
    job = db.job(job_id)
    others = [r for r in db.conn.execute("SELECT id, title FROM jobs WHERE lower(company) = lower(?) AND id != ?",
                                         (job["company"], job_id))]
    print(f"Job {job_id}: {job['company']}, {job['title']}")
    if others:
        print("  Other jobs at this company: " + "; ".join(f"#{r['id']} {r['title']}" for r in others))
        print("  Anyone found for both gets one email naming both roles, never two.")
    print(f"Next: job-hunter analyze, then job-hunter contacts --job {job_id}, then job-hunter draft --job {job_id}")
    return 0


def cmd_watch(args, config: Config, db: Database) -> int:
    added = db.add_company(args.ats, args.slug, args.name or "", origin="manual")
    print(f"{'Added' if added else 'Already watching'} {args.ats}/{args.slug}.")
    return 0


def cmd_watchlist(args, config: Config, db: Database) -> int:
    for entry in config.watchlist:
        db.add_company(entry.ats, entry.slug, entry.name, origin="config")
    for row in db.companies():
        state = f"error: {_clip(row['last_error'], 60)}" if row["last_error"] else (row["last_fetched_at"] or "not fetched yet")
        print(f"{row['ats']:<11} {row['slug']:<28} {row['origin']:<10} {state}")
    return 0


def cmd_status(args, config: Config, db: Database) -> int:
    for key, value in sorted(db.counts().items()):
        print(f"{key.replace('_', ' '):<22} {value}")
    usage = db.usage_summary()
    if usage:
        print("\nAPI use so far:")
        for row in usage:
            print(f"  {row['service']:<12} {row['action']:<18} {row['calls']:>5} calls  {row['credits'] or 0:g} credits")
    return 0


SERVE_HOST = "127.0.0.1"  # the dashboard has no login, so it must never listen on other interfaces


def cmd_serve(args, config: Config | None, db: Database | None) -> int:
    import socket
    import tempfile

    import uvicorn

    from .web import create_app

    with socket.socket() as probe:
        try:
            probe.bind((SERVE_HOST, args.port))
        except OSError:
            print(f"Port {args.port} is already in use (another dashboard?). Try --port {args.port + 1}.")
            return 1
    if args.demo:
        from .web.demo import NotConnected, demo_raw_config, demo_writer, seed_demo

        folder = Path(tempfile.mkdtemp(prefix="job-hunter-demo-"))
        # Sending off and no mail server: the demo cannot send, whatever config.yaml and .env say.
        app = create_app(seed_demo(folder), raw_config=demo_raw_config(folder), env={}, banner="Demo data",
                         imap_factory=NotConnected, gmail_links=True, writer_factory=demo_writer)
        print(f"Demo data (made-up people at example.com) in {folder}. Nothing can be sent.")
    else:
        app = create_app(config.database, config_path=args.config)
    print(f"Dashboard at http://{SERVE_HOST}:{args.port}  (local only; Ctrl+C to stop)")
    uvicorn.run(app, host=SERVE_HOST, port=args.port, log_level="warning")
    return 0


def cmd_send(args, config: Config, db: Database) -> int:
    from . import sending

    settings = sending.SendingSettings.from_raw(sending.load_raw_config(args.config))
    server = sending.MailServer.from_env(os.environ)
    factory = None
    if settings.sending_enabled and not args.dry_run:
        if server.missing():
            print("Set " + ", ".join(server.missing()) + " in .env first (see README: Gmail SMTP).")
            return 1
        factory = lambda: sending.smtp_mailer(server)  # noqa: E731
    report = sending.send_due(db, settings, factory, dry_run=args.dry_run, log=print)
    print(report.summary())
    for note in report.notes:
        print(f"  note: {note}")
    for title, items in (("would send", report.would_send), ("held", report.held),
                         ("blocked", report.blocked), ("failed", report.failed)):
        for item in items:
            print(f"  {title}: #{item.email_id} {item.label} <{item.to}>" + (f" ({item.detail})" if item.detail else ""))
    return 1 if report.failed else 0


def cmd_check_replies(args, config: Config, db: Database) -> int:
    from . import sending

    server = sending.MailServer.from_env(os.environ)
    missing = [k for k, v in (("SMTP_USER", server.user), ("SMTP_PASSWORD", server.password),
                              ("IMAP_HOST (or SMTP_HOST=smtp.gmail.com)", server.imap_host)) if not v]
    if missing:
        print("Set " + ", ".join(missing) + " in .env first.")
        return 1
    report = sending.check_replies(db, lambda: sending.imap_login(server), days=args.days)
    print(f"{report.checked} inbox messages checked, {report.recorded} new replies recorded.")
    if db.emails_in_drafts():
        from . import gmail

        synced = gmail.sync_sent(db, lambda: sending.imap_login(server), days=args.days)
        print(f"{len(synced.marked_sent)} of the emails saved to Gmail Drafts were found in Sent and recorded as sent.")
        report.notes.extend(synced.notes)
    for note in report.notes:
        print(f"  note: {note}")
    return 1 if report.notes else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="job-hunter", description=__doc__)
    parser.add_argument("--config", default="config.yaml", help="path to the config file")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create config.yaml and the database")

    p = sub.add_parser("ingest", help="fetch postings from the enabled sources")
    p.add_argument("--only", action="append", choices=["ats", "jsearch", "apify_linkedin", "wellfound"],
                   help="run just this source (repeatable), whether or not it is enabled")

    p = sub.add_parser("analyze", help="have the model read new postings and score fit")
    p.add_argument("--limit", type=int, help="analyse at most this many")
    p.add_argument("--rescore", action="store_true",
                   help="also check your resume again against every posting read earlier "
                        "(after changing a resume; the postings are not re-read)")

    p = sub.add_parser("add", help="add one posting by its Ashby, Greenhouse or Lever link")
    p.add_argument("url")

    p = sub.add_parser("skills", help="show your skills list and check its links against your resumes")
    p.add_argument("--short", action="store_true", help="one line per skill: no notes or resume lines")

    p = sub.add_parser("jobs", help="list stored jobs, best fit first")
    p.add_argument("--min-score", type=int)
    p.add_argument("--status")
    p.add_argument("--limit", type=int, default=50)

    p = sub.add_parser("show", help="show one job with its analysis and contacts")
    p.add_argument("job_id", type=int)

    p = sub.add_parser("contacts", help="find people and addresses for well-matched jobs")
    p.add_argument("--job", type=int, help="do just this job id, whatever its score")
    p.add_argument("--limit", type=int, help="process at most this many jobs")
    p.add_argument("--recheck", action="store_true",
                   help="re-label contacts already found: read their LinkedIn profiles for real titles, apply "
                        "the title rules, and warn on drafts to peers or people who left (no new searches)")

    p = sub.add_parser("people", help="list the contacts found so far")
    p.add_argument("--job", type=int)

    p = sub.add_parser("fill", help="open an application packet's real form in a browser window, filled in "
                                    "(never submits)")
    p.add_argument("id", type=int, help="the packet id (job-hunter apply prints it)")
    p.add_argument("--browser", default="default",
                   help="default (your default browser), chrome, msedge, or the path of a Chromium browser")
    p.add_argument("--no-model", action="store_true", help="place fields by fixed rules only")

    p = sub.add_parser("redraft", help="write drafts again in the current form, same person and version (sends nothing)")
    p.add_argument("ids", type=int, nargs="*", help="draft ids")
    p.add_argument("--job", type=int, help="every draft for this job id that is still waiting for review")

    p = sub.add_parser("draft", help="write an email for each contact with a usable address (sends nothing)")
    p.add_argument("--job", type=int, help="draft only for this job id")
    p.add_argument("--limit", type=int, help="write at most this many")

    p = sub.add_parser("drafts", help="list drafted emails and where their files are")
    p.add_argument("--status", choices=["draft", "approved", "rejected", "sent"])

    p = sub.add_parser("approve", help="approve a draft as edited in its file (sends nothing)")
    p.add_argument("email_id", type=int)
    p.add_argument("--checked", action="store_true", help="confirm you have dealt with the draft's warnings")

    p = sub.add_parser("reject", help="discard a draft")
    p.add_argument("email_id", type=int)

    p = sub.add_parser("apply", help="build an application packet for a job, to review on the dashboard "
                                     "(submits nothing)")
    p.add_argument("target", help="a job id, or an Ashby, Greenhouse or Lever posting link")
    p.add_argument("--no-model", action="store_true", help="leave free-text questions blank instead of drafting them")
    p.add_argument("--rebuild", action="store_true", help="replace the job's draft packet")

    p = sub.add_parser("watch", help="add a company job board to the watch list")
    p.add_argument("ats", choices=["greenhouse", "lever", "ashby"])
    p.add_argument("slug")
    p.add_argument("--name")

    sub.add_parser("watchlist", help="list the company job boards being polled")
    sub.add_parser("status", help="counts and API use")

    p = sub.add_parser("serve", help="open the local dashboard (binds to 127.0.0.1 only)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--demo", action="store_true", help="show made-up demo data instead of yours (never sends)")

    p = sub.add_parser("send", help="send approved emails whose time has come (dry unless sending is on)")
    p.add_argument("--dry-run", action="store_true", help="report what would be sent, send nothing")

    p = sub.add_parser("check-replies", help="read the inbox over IMAP and record replies to sent emails")
    p.add_argument("--days", type=int, default=30, help="look at messages from the last N days")
    return parser


COMMANDS = {
    "ingest": cmd_ingest, "analyze": cmd_analyze, "skills": cmd_skills, "jobs": cmd_jobs, "show": cmd_show,
    "contacts": cmd_contacts, "people": cmd_people, "watch": cmd_watch, "add": cmd_add,
    "draft": cmd_draft, "redraft": cmd_redraft, "fill": cmd_fill, "drafts": cmd_drafts, "approve": cmd_approve, "reject": cmd_reject,
    "watchlist": cmd_watchlist, "status": cmd_status,
}
COMMANDS.update({"serve": cmd_serve, "send": cmd_send, "check-replies": cmd_check_replies})
COMMANDS.update({"apply": cmd_apply})


def main(argv: list[str] | None = None) -> int:
    # Postings contain every script under the sun; never crash on a console that can't show one.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    load_dotenv()
    args = build_parser().parse_args(argv)
    if args.command == "init":
        return cmd_init(args)
    if args.command == "serve" and args.demo:
        return cmd_serve(args, None, None)  # needs no config.yaml or database
    try:
        config = load_config(args.config)
    except FileNotFoundError as exc:
        print(f"{exc}\nRun `job-hunter init` first.")
        return 1
    db = Database(config.database)
    try:
        return COMMANDS[args.command](args, config, db)
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
