"""jobhunt: find jobs, tailor your resume, check it, track applications. You press Submit."""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys
import textwrap
import webbrowser
from datetime import datetime
from pathlib import Path

from jobhunt import config
from jobhunt.app import App, ApplyBlocked, RunSummary
from jobhunt.db import STATUSES, Job
from jobhunt.llm import ClaudeCLI, LLMError
from jobhunt.posting import PostingError, Reader, from_text
from jobhunt.search import has_job_type, is_remote


def _app(_args: argparse.Namespace) -> tuple[App, ClaudeCLI]:
    cfg = config.load()
    llm = ClaudeCLI(model=cfg.model)
    return App(cfg, llm), llm


def _open(target: str, reveal: bool = False) -> None:
    if sys.platform == "darwin":
        subprocess.run(["open", "-R", target] if reveal else ["open", target], check=False)
    elif not reveal:
        webbrowser.open(target)


def _row(job: Job) -> str:
    fit = f"{job.fit:>3}" if job.fit is not None else "  -"
    ats = f"{job.ats:>3}" if job.ats is not None else "  -"
    return (
        f"#{job.id:<5} fit {fit}  ats {ats}  {job.status:<12} "
        f"{(job.company or '?')[:24]:<24}  {job.title[:50]}"
    )


def _report(summary: RunSummary, llm: ClaudeCLI) -> None:
    s = summary.search
    if s is not None:
        dropped = ", ".join(f"{n} {why}" for why, n in s.dropped.items()) or "none"
        print(
            f"\nFound {s.found} postings, dropped {sum(s.dropped.values())} ({dropped}), "
            f"{summary.added} new."
        )
    print(f"Scored {summary.scored}. Tailored resumes: {len(summary.tailored)}.")
    for e in summary.errors:
        print(f"  ! {e}")
    if llm.total_cost_usd:
        print(f"Claude usage: ${llm.total_cost_usd:.2f}")


# --- commands --------------------------------------------------------------------------


def cmd_init(args: argparse.Namespace) -> None:
    path = config.init_home()
    print(
        f"Settings: {path}\nEdit it (what to search for, where, what matters to you), then:\n"
        f"  jobhunt resume <your resume .docx/.pdf>\n  jobhunt run"
    )


def cmd_resume(args: argparse.Namespace) -> None:
    app, _ = _app(args)
    print("Reading your resume...")
    warnings = app.import_resume(Path(args.file).expanduser())
    print(f"Saved: {app.cfg.resume_json}")
    print("Open it and check every line. Tailoring only ever uses what's in this file.")
    for w in warnings:
        print(f"  ! {w}")


def cmd_run(args: argparse.Namespace) -> None:
    app, llm = _app(args)
    summary = app.run()
    _report(summary, llm)
    _print_next(app)


def cmd_find(args: argparse.Namespace) -> None:
    app, llm = _app(args)
    summary = RunSummary()
    app.find(summary)
    app.export()
    _report(summary, llm)


def cmd_score(args: argparse.Namespace) -> None:
    app, llm = _app(args)
    summary = RunSummary()
    app.score(summary, args.limit)
    app.export()
    _report(summary, llm)


def cmd_tailor(args: argparse.Namespace) -> None:
    app, _ = _app(args)
    job = app.require(args.id)
    if not job.keywords:
        print("Scoring it first...")
        job = app.score_one(job)
    path, report, result = app.tailor(job)
    app.export()
    print(f"Resume: {path}\nATS check: {report.score}/100")
    if report.missing:
        print(f"Keywords not in the resume: {', '.join(report.missing)}")
    for w in [*report.issues, *result.warnings]:
        print(f"  ! {w}")
    if result.changes:
        print(f"What changed: {result.changes}")


def _print_next(app: App) -> None:
    ready = app.store.list(["ready"])
    if ready:
        print("\nReady to apply (best first):")
        for job in ready[:10]:
            print("  " + _row(job))
        print(f"\nNext: jobhunt apply {ready[0].id}")
    print(f"Spreadsheet: {app.cfg.sheet_path}")


def cmd_list(args: argparse.Namespace) -> None:
    app, _ = _app(args)
    statuses = [args.status] if args.status else ["ready", "scored", "applied", "interviewing"]
    jobs = app.store.list(statuses)
    if not jobs:
        print("Nothing here yet. Run: jobhunt run")
    for job in jobs[: args.limit]:
        print(_row(job))


def cmd_show(args: argparse.Namespace) -> None:
    app, _ = _app(args)
    _show(app.require(args.id))


def _show(job: Job) -> None:
    contact = [x for x in (job.recruiter_name, job.recruiter_email, job.recruiter_phone) if x]
    lines = [
        job.label(),
        f"  {job.location or ''}{'  (remote)' if job.remote else ''}   {job.salary or ''}",
        f"  Fit {job.fit}/100: {job.reasons or ''}",
        f"  Watch out: {job.watch_out}" if job.watch_out else "",
        f"  Missing keywords: {', '.join(job.missing)}" if job.missing else "",
        f"  ATS {job.ats}/100 (required keywords: {job.ats_required}%): {job.ats_notes or 'ok'}"
        if job.ats is not None
        else "",
        f"  Recruiter: {' · '.join(contact)}" if contact else "",
        f"  Resume: {job.resume_path}" if job.resume_path else "",
        f"  Link: {job.apply_url}",
        f"  Status: {job.status}" + (f" (applied {job.applied})" if job.applied else ""),
        textwrap.indent(job.notes, "  Note: ") if job.notes else "",
    ]
    print("\n".join(line for line in lines if line))


def cmd_apply(args: argparse.Namespace) -> None:
    app, _ = _app(args)
    job = app.require(args.id)
    if not job.resume_path:
        print("No tailored resume yet. Run first: jobhunt tailor", job.id)
        return
    try:
        app.check_can_apply(job)
    except ApplyBlocked as exc:
        _show(job)
        print(f"\nNot opening it: {exc}\nThen run: jobhunt tailor {job.id}")
        return
    _show(job)
    print(
        "\nOpening the job page and your tailored resume. Fill in the form, attach the"
        "\nresume, read everything once, and press Submit yourself."
    )
    _open(job.apply_url)
    _open(job.resume_path, reveal=True)
    try:
        answer = input("\nDid you submit the application? [y/N] ").strip().lower()
    except EOFError:
        answer = ""
    if answer in ("y", "yes"):
        job = app.mark(job.id or args.id, "applied")
        print(f"Marked as applied on {job.applied}. Spreadsheet updated.")
    else:
        print(f"Not marked. Later: jobhunt mark {job.id} applied")


def _clipboard() -> str:
    if sys.platform != "darwin":
        raise PostingError("--clipboard works on macOS only; use --file instead")
    return subprocess.run(["pbpaste"], capture_output=True, text=True, check=False).stdout


def cmd_add(args: argparse.Namespace) -> None:
    app, llm = _app(args)
    pasted = ""
    if args.clipboard:
        pasted = _clipboard()
    elif args.file:
        pasted = Path(args.file).expanduser().read_text()
    if not args.links and not pasted:
        print("Give a job link, or copy the job description and use --clipboard.")
        return

    reader = Reader(app.ask)
    found: list[Job] = []
    for link in args.links:
        try:
            found.append(reader.from_url(link))
        except PostingError as exc:
            if pasted and len(args.links) == 1:
                print(f"Couldn't read {link} ({exc}); using the text you copied instead.")
                found.append(from_text(app.ask, pasted, link))
                pasted = ""
            else:
                print(
                    f"  ! {link}: {exc}.\n    Open it, copy the whole job description, then run:"
                    f"\n    jobhunt add '{link}' --clipboard"
                )
    if pasted:
        found.append(from_text(app.ask, pasted))

    for posting in found:
        job, new = app.add(posting)
        print()
        if not new:
            print(f"Already in your list as #{job.id}:")
        _show(job)
        notes = []
        if app.cfg.remote_only and not is_remote(job):
            notes.append("it doesn't clearly say remote")
        if app.cfg.job_type and not has_job_type(job, app.cfg.job_type):
            notes.append(f"it doesn't look like a {app.cfg.job_type} role")
        if notes:
            print(f"  Heads up: {' and '.join(notes)} (your settings ask for that).")
        if new and (job.fit or 0) >= 50:
            print(f"  Next: close the gaps you really have, then: jobhunt tailor {job.id}")
    if llm.total_cost_usd:
        print(f"\nClaude usage: ${llm.total_cost_usd:.2f}")


def cmd_mark(args: argparse.Namespace) -> None:
    app, _ = _app(args)
    job = app.mark(args.id, args.status, args.note)
    print(_row(job))


def cmd_note(args: argparse.Namespace) -> None:
    app, _ = _app(args)
    job = app.require(args.id)
    job = app.mark(args.id, job.status, args.text)
    print(f"Saved note on {job.label()}.")


def cmd_ui(args: argparse.Namespace) -> None:
    from jobhunt.web import serve

    serve(port=args.port, open_browser=not args.no_open)


def cmd_daily(args: argparse.Namespace) -> None:
    from jobhunt import daily, explore

    app, llm = _app(args)
    listings = explore.ListingStore(explore.store_path(app.cfg))
    app.say = lambda _m: None  # the run says what matters itself
    print(f"Morning run {datetime.now():%Y-%m-%d %H:%M}")
    try:
        report = daily.run(app, listings, find_jobs=not args.explore_only)
    finally:
        listings.close()
        app.close()
    print(report.headline())
    if llm.total_cost_usd:
        print(f"Claude usage: ${llm.total_cost_usd:.2f}")
    if args.notify:
        daily.notify(report.headline())


def cmd_contacts(args: argparse.Namespace) -> None:
    """People you know (from LinkedIn's Connections.csv, which you download yourself)."""
    from jobhunt import contacts

    cfg = config.load()
    store = contacts.ContactStore(contacts.path(cfg.root))
    try:
        if args.action == "import":
            if not args.file:
                raise ValueError("Give the Connections.csv (or the .zip LinkedIn sent you).")
            people = contacts.parse(contacts.read_file(Path(args.file).expanduser()))
            print(store.add(people).text())
        elif args.action == "forget":
            store.forget()
            print("Forgot every imported contact.")
        n = store.count()
        print(f"{n['contacts']:,} contacts, {n['with_company']:,} with a company "
              f"(kept in {contacts.path(cfg.root)}, only on this Mac).")  # fmt: skip
    finally:
        store.close()


def cmd_h1b(args: argparse.Namespace) -> None:
    """The government's H-1B records (files you download), and what they say about a company."""
    from jobhunt import h1b

    cfg = config.load()
    store = h1b.H1BStore(h1b.path(cfg.root))
    try:
        if args.action == "import":
            files = [Path(f).expanduser() for f in args.args]
            if not files:
                files = h1b.downloads(Path.home() / "Downloads")
                if not files:
                    raise ValueError(
                        "Give the files, or download them to ~/Downloads first: "
                        f"LCA_Disclosure_Data_FY....xlsx from {h1b.DOL_PAGE} and the USCIS "
                        f"Employer Data Hub .csv from {h1b.USCIS_PAGE}"
                    )
            for f in files:
                print(f"Importing {f.name} (a big .xlsx takes a few minutes)...", flush=True)
                print(store.import_file(f, say=lambda m: print(m, flush=True)))
        elif args.action == "show":
            company = " ".join(args.args)
            got = store.summary(company, args.title or "")
            print(h1b.text(got) if got else f"No H-1B records found for {company!r}.")
            return
        st = store.status()
        print(f"{st['lca']:,} certified H-1B LCAs (latest FY{st['lca_latest'] or '-'}), "
              f"{st['uscis']:,} USCIS employer rows (latest FY{st['uscis_latest'] or '-'}), "
              f"in {h1b.path(cfg.root)}.")  # fmt: skip
    finally:
        store.close()


def cmd_alerts(args: argparse.Namespace) -> None:
    """The light check: watched career pages, then new matches for your saved searches."""
    from jobhunt import alerts, explore
    from jobhunt.db import JobStore

    cfg = config.load()
    if args.action in ("on", "off"):
        st = alerts.schedule(cfg, args.action == "on", args.start, args.end)
    elif args.action == "status":
        st = alerts.status(cfg.root)
    else:
        st = None
    if st is not None:
        if st["on"]:
            print(
                f"Alerts: on, Mon\u2013Fri every {st['every']} hours "
                f"from {st['from']}:00 to {st['to']}:00 (log: ~/JobHunt/alerts.log)"
            )
        else:
            print("Alerts: off")
        for s in st["searches"]:
            print(f"  {s['name']} (last check: {s.get('last_check') or 'not yet'})")
        return
    jobs = JobStore(cfg.db_path)
    on_board = {j.url: j.id for j in jobs.list() if j.id is not None}
    jobs.close()
    listings = explore.ListingStore(explore.store_path(cfg))
    print(f"Alerts check {datetime.now():%Y-%m-%d %H:%M}")
    try:
        report = alerts.check(
            cfg, listings, notify=alerts.notify_mac if args.notify else None,
            on_board=on_board, say=print,
        )  # fmt: skip
    finally:
        listings.close()
    if report.read:
        print(report.read)
    for line in report.lines:
        print(line)


def cmd_companies(args: argparse.Namespace) -> None:
    """Company career pages Explore reads: list, add, remove, seed, check, import."""
    from jobhunt import crawl, discover, explore

    cfg = config.load()
    store = explore.ListingStore(explore.store_path(cfg))
    try:
        if args.action == "list":
            rows = store.companies(inactive=True)
            in_config = set(cfg.companies)
            for entry in cfg.companies:
                print(f"{entry:<50} (config.yaml)")
            for r in rows:
                entry = f"{r['portal']}:{r['slug']}"
                if entry in in_config:
                    continue
                jobs = "-" if r["jobs"] is None else r["jobs"]
                state = "" if r["status"] == "active" else f"  [{r['status']}]"
                print(
                    f"{entry[:50]:<50} {r['name'][:30]:<30} {r['via']:<5} "
                    f"checked {(r['checked'] or 'never')[:10]:<10} jobs {jobs}{state}"
                )
            active = sum(1 for r in rows if r["status"] == "active")
            print(f"{active} active, {len(rows) - active} inactive; {len(cfg.companies)} in config")
        elif args.action == "add":
            if not args.target:
                raise ValueError("Give a career page link or a company name.")
            found = discover.find_from_text(" ".join(args.target), explore._fetch_big)
            if not found:
                raise ValueError("No job board found there. Try a link to one of its job posts.")
            for f in found:
                added = store.watch(f.portal, f.slug, f.name, "you")
                print(("Added " if added else "Already watching ") + f"{f.label()} ({f.entry})")
        elif args.action == "remove":
            target = " ".join(args.target or [])
            parsed = discover.parse_ats_url(target)
            portal, _, slug = (":".join(parsed) if parsed else target).partition(":")
            if not store.ignore(portal, slug):
                raise ValueError(f"Not a watched company: {target} (see: jobhunt companies list)")
            print(f"Removed {portal}:{slug}; it won't be added back by itself.")
        elif args.action == "seed":
            report = crawl.seed(
                store, crawls=args.crawls, pages=args.pages, check=args.check, say=print
            )
            print(report.text())
            for e in report.errors[:5]:
                print(f"Note: {e}")
        elif args.action == "import":
            if not args.target:
                raise ValueError("Give a file or folder of career page links to import.")
            report = crawl.import_list(
                store, Path(" ".join(args.target)), check=args.check, say=print
            )
            print(report.text())
            for e in report.errors[:5]:
                print(f"Note: {e}")
        elif args.action == "verify":
            report = crawl.SeedReport()
            print(f"Checking the queued company job boards ({store.pending_seeds_count():,})...")
            crawl.verify_queue(
                store, lambda: discover.polite(crawl.fetch_api), report,
                limit=None if args.all else args.check, say=print,
            )  # fmt: skip
            print(report.text())
        elif args.action == "check":
            report = explore.refresh(
                cfg, store, sources=["portals"], budget=args.minutes * 60, say=print
            )
            print(report.text())
            for e in report.errors[:5]:
                print(f"Note: {e}")
    finally:
        store.close()


def cmd_schedule(args: argparse.Namespace) -> None:
    from jobhunt import daily

    if args.action == "on":
        st = daily.schedule_on(config.load(), args.at)
    elif args.action == "off":
        st = daily.schedule_off()
    else:
        st = daily.schedule_status()
    if st["on"]:
        print(f"Morning run: on, {st['days']} at {st['time']} (log: ~/JobHunt/daily.log)")
    else:
        print("Morning run: off. Turn it on with: jobhunt schedule on --at 07:30")


def cmd_mcp(args: argparse.Namespace) -> None:
    from jobhunt import claude_mcp

    cfg = config.load()
    if args.install:
        done = claude_mcp.install_desktop(cfg)
        what = "Updated" if done["updated"] else "Added"
        print(f"{what} the jobhunt server in Claude Desktop's settings: {done['path']}")
        if done["backup"]:
            print(f"The previous file is kept as {done['backup']}")
        print("Quit and reopen Claude Desktop to connect it.\n")
        print("For Claude Code, run this once:")
        print(f"  {claude_mcp.claude_code_command(cfg)}")
        return
    try:
        import mcp  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            "The MCP package isn't installed: pip install -e . (or: pip install mcp)"
        ) from exc
    claude_mcp.serve(cfg, ClaudeCLI(model=cfg.model))


def cmd_sheet(args: argparse.Namespace) -> None:
    app, _ = _app(args)
    path = app.export()
    print(path)
    if not args.no_open:
        _open(str(path))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="jobhunt", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create ~/JobHunt and its settings file").set_defaults(fn=cmd_init)
    s = sub.add_parser("resume", help="import your master resume (.docx/.pdf/.md/.txt)")
    s.add_argument("file")
    s.set_defaults(fn=cmd_resume)
    sub.add_parser("run", help="find + score + tailor the best matches").set_defaults(fn=cmd_run)
    sub.add_parser("find", help="only search for new jobs").set_defaults(fn=cmd_find)
    s = sub.add_parser("score", help="only score new jobs")
    s.add_argument("--limit", type=int)
    s.set_defaults(fn=cmd_score)
    s = sub.add_parser("tailor", help="tailor your resume for one job")
    s.add_argument("id", type=int)
    s.set_defaults(fn=cmd_tailor)
    s = sub.add_parser("list", help="list jobs, best first")
    s.add_argument("--status", choices=STATUSES)
    s.add_argument("--limit", type=int, default=30)
    s.set_defaults(fn=cmd_list)
    s = sub.add_parser("show", help="details of one job")
    s.add_argument("id", type=int)
    s.set_defaults(fn=cmd_show)
    s = sub.add_parser("apply", help="open the job and resume; you submit; then it's tracked")
    s.add_argument("id", type=int)
    s.set_defaults(fn=cmd_apply)
    s = sub.add_parser(
        "add",
        help="add a job you found: a link (Dice, LinkedIn, careers page) or a copied description",
    )
    s.add_argument("links", nargs="*", metavar="link")
    src = s.add_mutually_exclusive_group()
    src.add_argument(
        "--clipboard",
        action="store_true",
        help="use the job description you copied (for pages that can't be read)",
    )
    src.add_argument("--file", help="read the job description from a text file")
    s.set_defaults(fn=cmd_add)
    s = sub.add_parser("mark", help="set a job's status, e.g. applied, interviewing, rejected")
    s.add_argument("id", type=int)
    s.add_argument("status", choices=STATUSES)
    s.add_argument("--note")
    s.set_defaults(fn=cmd_mark)
    s = sub.add_parser("note", help="add a note to a job")
    s.add_argument("id", type=int)
    s.add_argument("text")
    s.set_defaults(fn=cmd_note)
    s = sub.add_parser("ui", help="open the board in your browser (this Mac only)")
    s.add_argument("--port", type=int, default=8790)
    s.add_argument("--no-open", action="store_true", help="don't open the browser")
    s.set_defaults(fn=cmd_ui)
    s = sub.add_parser(
        "daily", help="the morning run: refresh Explore, run your searches, sum up what's waiting"
    )
    s.add_argument("--explore-only", action="store_true", help="skip the searches (no AI)")
    s.add_argument("--notify", action="store_true", help="show a macOS notification when done")
    s.set_defaults(fn=cmd_daily)
    s = sub.add_parser(
        "contacts", help="people you know, from LinkedIn's Connections.csv you download"
    )
    s.add_argument("action", choices=("import", "count", "forget"), nargs="?", default="count")
    s.add_argument("file", nargs="?", help="import: Connections.csv or the .zip it came in")
    s.set_defaults(fn=cmd_contacts)
    s = sub.add_parser(
        "h1b", help="H-1B records from DOL and USCIS files you download: import, status, show"
    )
    s.add_argument("action", choices=("import", "status", "show"), nargs="?", default="status")
    s.add_argument("args", nargs="*", help="import: files (default: ~/Downloads); show: company")
    s.add_argument("--title", help="show: a job title, to count this employer's similar filings")
    s.set_defaults(fn=cmd_h1b)
    s = sub.add_parser(
        "alerts", help="the light check for new matches of your saved searches (no AI)"
    )
    s.add_argument("action", choices=("check", "on", "off", "status"), nargs="?", default="check")
    s.add_argument("--notify", action="store_true", help="show a macOS notification per search")
    s.add_argument("--start", type=int, default=8, help="first hour for 'on' (default 8)")
    s.add_argument("--end", type=int, default=20, help="last hour for 'on' (default 20)")
    s.set_defaults(fn=cmd_alerts)
    s = sub.add_parser("schedule", help="run the morning run by itself every weekday (macOS)")
    s.add_argument("action", choices=("on", "off", "status"), nargs="?", default="status")
    s.add_argument("--at", default="07:30", help="time of day, HH:MM (default 07:30)")
    s.set_defaults(fn=cmd_schedule)
    s = sub.add_parser("mcp", help="connect Claude: a local MCP server for Claude Desktop/Code")
    s.add_argument(
        "--install",
        action="store_true",
        help="add it to Claude Desktop and show the Claude Code command",
    )
    s.set_defaults(fn=cmd_mcp)
    s = sub.add_parser(
        "companies",
        help="company career pages Explore reads: list, add <link>, remove, seed, check, import",
    )
    s.add_argument("action", choices=["list", "add", "remove", "seed", "verify", "check", "import"])
    s.add_argument(
        "target",
        nargs="*",
        help="add: a career page link or name; remove: link or id; import: a file or folder",
    )
    s.add_argument("--crawls", type=int, default=2, help="seed: newest Common Crawl crawls")
    s.add_argument("--pages", type=int, default=2, help="seed: index pages per job site")
    s.add_argument(
        "--check", type=int, default=200, help="seed, import, verify: companies to check now"
    )
    s.add_argument("--all", action="store_true", help="verify: the whole queue")
    s.add_argument("--minutes", type=float, default=10, help="check: time budget")
    s.set_defaults(fn=cmd_companies)
    s = sub.add_parser("sheet", help="rebuild and open the spreadsheet")
    s.add_argument("--no-open", action="store_true")
    s.set_defaults(fn=cmd_sheet)
    return p


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    args = build_parser().parse_args(argv)
    try:
        args.fn(args)
    except (
        config.ConfigError,
        FileNotFoundError,
        KeyError,
        ValueError,
        LLMError,
        PostingError,
        ApplyBlocked,
        RuntimeError,
    ) as exc:
        msg = exc.args[0] if isinstance(exc, KeyError) and exc.args else exc
        print(f"jobhunt: {msg}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped. Everything finished so far is saved.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
