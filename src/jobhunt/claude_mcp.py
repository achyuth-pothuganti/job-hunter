"""Connect Claude: a local MCP server, so Claude Desktop or Claude Code can use your board.

`jobhunt mcp` speaks MCP over stdio (Claude starts it; nothing listens on the network).
Its tools read your board, search Explore, add and tailor jobs, and keep tracking up to
date. There is no apply or submit tool: applying stays with you, in your browser.

`jobhunt mcp --install` adds a "jobhunt" entry to Claude Desktop's settings file (after
backing it up; other servers are kept) and prints the `claude mcp add` command for
Claude Code.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
import threading
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any, TypedDict

from jobhunt import daily, explore, today, tracking
from jobhunt.app import App, ApplyBlocked
from jobhunt.config import Config
from jobhunt.db import STATUSES, Job
from jobhunt.llm import LLMError
from jobhunt.posting import PostingError, Reader, from_text

NAME = "jobhunt"
INSTRUCTIONS = (
    "Job Hunter: the user's own job board, on their Mac. Use it to see what to do today, "
    "look at jobs, search Explore listings, add jobs, tailor resumes and record what "
    "happened (applied, replied, interviewing, rejected). Tailoring only rewords what is "
    "already in the user's master resume; never suggest adding skills they don't have. "
    "You can't apply or submit anything: the user applies in their own browser."
)
STATUS_WORDS = ", ".join(STATUSES)
MAX_ROWS = 50


class ToolFailed(Exception):
    """A tool's plain-language refusal (unknown job, rule not met)."""


class ExploreFilters(TypedDict, total=False):
    remote: bool  # only clearly remote listings
    contract: bool  # only contract roles
    us_ok: bool  # only listings open to the US
    pay_listed: bool  # only listings that show pay
    posted_within_days: int  # 0 = any time
    source: str  # himalayas, jobicy, remoteok, remotive, dice, portals, adzuna
    hide_on_board: bool  # skip listings already on the board (default true)
    limit: int  # at most this many rows (default 25, at most 50)


def _short(job: Job, app: App) -> dict[str, Any]:
    return {
        "id": job.id,
        "title": job.title,
        "company": job.company,
        "status": job.status,
        "fit": job.fit,
        "ats": app.apply_score(job),
        "salary": job.salary,
        "location": job.location,
        "applied": job.applied,
        "follow_up": (d := tracking.follow_up_due(job)) and d.isoformat(),
        "url": job.apply_url,
    }


def _age(row: dict[str, Any], on: date) -> int | None:
    try:
        day = date.fromisoformat((row.get("posted") or row.get("found") or "")[:10])
    except ValueError:
        return None
    return max(0, (on - day).days)


def filter_listings(
    rows: list[dict[str, Any]],
    query: str,
    filters: ExploreFilters,
    on_board: set[str],
    on: date,
) -> list[dict[str, Any]]:
    """The same filters the Explore page has, for Claude."""

    def flat(s: str) -> str:
        return s.lower().replace("-", " ").replace("/", " ")

    words = [flat(w) for w in query.replace(",", " ").split() if w]
    days = int(filters.get("posted_within_days") or 0)
    source = str(filters.get("source") or "").strip().lower()
    out = []
    for r in rows:
        if filters.get("remote") and not r["remote"]:
            continue
        if filters.get("contract") and not r["contract"]:
            continue
        if filters.get("us_ok") and not r["us_ok"]:
            continue
        if filters.get("pay_listed") and not r["salary"]:
            continue
        if filters.get("hide_on_board", True) and r["url"] in on_board:
            continue
        if source and r["source"] != source:
            continue
        if days:
            age = _age(r, on)
            if age is None or age > days:
                continue
        text = flat(" ".join(str(r.get(k) or "") for k in ("title", "company", "location",
                                                             "job_type", "search")))  # fmt: skip
        if any(w not in text for w in words):
            continue
        out.append(r)
    return out


class Tools:
    """What Claude can do. Each method returns plain data; errors are ToolFailed."""

    def __init__(
        self,
        app: App,
        listings: explore.ListingStore,
        *,
        reader_factory: Callable[[Any], Reader] = Reader,
        agents: Path | None = None,
    ) -> None:
        self.app = app
        self.listings = listings
        self._reader_factory = reader_factory
        self._agents = agents
        self._lock = threading.Lock()  # tools run in worker threads; one at a time
        self._said: list[str] = []
        # stdout carries the MCP messages: progress goes into each answer instead.
        app.say = self._said.append

    def _job(self, job_id: int) -> Job:
        job = self.app.store.get(int(job_id))
        if job is None:
            raise ToolFailed(f"There's no job #{job_id} on the board.")
        return job

    def today(self) -> dict[str, Any]:
        with self._lock:
            data = today.build(
                self.app, self.listings, schedule=daily.schedule_status(self._agents)
            )
        for item in data["follow_up"]:
            item.pop("draft", None)  # long; show_job has the details
        return data

    def list_jobs(self, status: str = "") -> dict[str, Any]:
        status = status.strip().lower()
        if status and status not in STATUSES:
            raise ToolFailed(f"Unknown status '{status}'. Use one of: {STATUS_WORDS}.")
        with self._lock:
            jobs = self.app.store.list([status] if status else None)
            rows = [_short(j, self.app) for j in jobs[:MAX_ROWS]]
        return {"count": len(jobs), "shown": len(rows), "jobs": rows}

    def show_job(self, job_id: int) -> dict[str, Any]:
        with self._lock:
            job = self._job(job_id)
            data = _short(job, self.app) | {
                "fit_reasons": job.reasons,
                "watch_out": job.watch_out,
                "job_type": job.job_type,
                "remote": job.remote,
                "date_posted": job.date_posted,
                "required_keywords": job.keywords,
                "preferred_keywords": job.preferred,
                "missing_from_resume": job.missing,
                "ats_all_keywords": job.ats,
                "ats_required_keywords": job.ats_required,
                "ats_notes": job.ats_notes,
                "tailored_resume": job.resume_path,
                "recruiter": {
                    "name": job.recruiter_name,
                    "email": job.recruiter_email,
                    "phone": job.recruiter_phone,
                },
                "follow_ups": job.follow_ups,
                "replied": job.replied,
                "interviewed": job.interviewed,
                "notes": job.notes,
                "source": tracking.source_of(job),
                "description": (job.description or "")[:6000],
            }
            try:
                self.app.check_can_apply(job)
                data["meets_apply_rule"] = True
            except ApplyBlocked as exc:
                data["meets_apply_rule"] = False
                data["apply_rule"] = str(exc)
        return data

    def search_explore(
        self, query: str = "", filters: ExploreFilters | None = None
    ) -> dict[str, Any]:
        filters = filters or {}
        limit = max(1, min(MAX_ROWS, int(filters.get("limit") or 25)))
        with self._lock:
            on_board = {j.url for j in self.app.store.list()}
            rows = filter_listings(self.listings.rows(), query, filters, on_board, date.today())
            last = self.listings.last_refresh()
        keep = ("id", "title", "company", "location", "salary", "posted", "source", "url",
                "remote", "contract", "job_type")  # fmt: skip
        return {
            "matching": len(rows),
            "shown": min(limit, len(rows)),
            "last_refresh": last,
            "listings": [{k: r.get(k) for k in keep} for r in rows[:limit]],
            "next": "add_listing(id) puts one on the board and scores it.",
        }

    def add_listing(self, listing_id: int) -> dict[str, Any]:
        with self._lock:
            item = self.listings.get(int(listing_id))
            if item is None:
                raise ToolFailed(f"No Explore listing #{listing_id} (it may have expired).")
            self._said.clear()
            result = self.app.add_listings([item], self._reader_factory(self.app.ask))
            out: dict[str, Any] = {"summary": result.text(), "progress": list(self._said)}
            if result.stopped:
                out["stopped"] = result.stopped
            if result.failed:
                out["failed"] = result.failed
            job = self.app.store.find(item.as_job())
            if job is not None:
                out["job"] = _short(job, self.app)
        return out

    def add_job(self, link: str = "", text: str = "") -> dict[str, Any]:
        link, text = link.strip(), text.strip()
        if not link and not text:
            raise ToolFailed("Give a job link, or the job description's text.")
        if link and not link.startswith(("https://", "http://")):
            raise ToolFailed("A link starts with https://")
        with self._lock:
            reader = self._reader_factory(self.app.ask)
            posting = None
            note = ""
            if link:
                try:
                    posting = reader.from_url(link)
                except PostingError as exc:
                    if not text:
                        raise ToolFailed(
                            f"Couldn't read that page ({exc}). Paste the job description "
                            "as text (with the link) instead."
                        ) from exc
                    note = f"Couldn't read the page ({exc}); used the text instead."
            if posting is None:
                posting = from_text(self.app.ask, text[:60_000], link or None)
            job, new = self.app.add(posting)
        out = {"new": new, "job": _short(job, self.app), "fit_reasons": job.reasons}
        if not new:
            out["summary"] = f"Already on the board as #{job.id}."
        if note:
            out["note"] = note
        return out

    def tailor(self, job_id: int) -> dict[str, Any]:
        with self._lock:
            job = self._job(job_id)
            if not job.keywords:
                job = self.app.score_one(job)
            path, report, result = self.app.tailor(job)
            self.app.export()
            job = self._job(job_id)
        return {
            "job": _short(job, self.app),
            "resume": str(path),
            "ats_all_keywords": report.score,
            "ats_required_keywords": report.required_score,
            "missing_keywords": report.missing,
            "checks": [*report.issues, *result.warnings],
            "what_changed": result.changes,
            "honesty": "Only facts from the master resume were used. Missing keywords stay "
            "missing until the user confirms they really have that skill.",
        }

    def mark(self, job_id: int, status: str, note: str = "") -> dict[str, Any]:
        status = status.strip().lower()
        if status not in STATUSES:
            raise ToolFailed(f"Unknown status '{status}'. Use one of: {STATUS_WORDS}.")
        stamped = f"{datetime.now():%b %d}: {note.strip()[:2000]}" if note.strip() else None
        with self._lock:
            self._job(job_id)
            try:
                job = self.app.mark(int(job_id), status, stamped)
            except ApplyBlocked as exc:
                raise ToolFailed(str(exc)) from exc
        return {"job": _short(job, self.app)}

    def followed_up(self, job_id: int, snooze_days: int = 0) -> dict[str, Any]:
        with self._lock:
            self._job(job_id)
            try:
                job = self.app.followed_up(int(job_id), snooze_days=max(0, int(snooze_days)))
            except ValueError as exc:
                raise ToolFailed(str(exc)) from exc
        return {"job": _short(job, self.app), "next_follow_up": job.follow_up}

    def stats(self) -> dict[str, Any]:
        with self._lock:
            jobs = self.app.store.list()
        return tracking.stats(jobs, date.today())


def build_server(tools: Tools) -> Any:
    """The MCP server with the board's tools (the official `mcp` SDK)."""
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp_types import ToolAnnotations

    server = MCPServer(NAME, instructions=INSTRUCTIONS)
    read = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
    write = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
    web = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)

    def guard(fn: Callable[..., Any]) -> Callable[..., Any]:
        def run(*args: Any, **kw: Any) -> Any:
            try:
                return fn(*args, **kw)
            except (ToolFailed, ValueError, KeyError, LLMError, PostingError) as exc:
                msg = exc.args[0] if isinstance(exc, KeyError) and exc.args else exc
                raise ToolError(str(msg)) from exc
            except FileNotFoundError as exc:
                raise ToolError(
                    f"{exc}. Import a master resume first: jobhunt resume <file>"
                ) from exc

        return run

    @server.tool(annotations=read)
    def today() -> dict[str, Any]:
        """What to do now, in order: follow-ups due, jobs ready to apply (they meet the
        user's ATS rule), jobs a few points short (and what's missing), good fits not
        tailored yet, new Explore listings, and answer-rate stats."""
        return guard(tools.today)()

    @server.tool(annotations=read)
    def list_jobs(status: str = "") -> dict[str, Any]:
        """Jobs on the board, best fit first. status: empty for all, or one of new, scored,
        ready, applied, replied, interviewing, offer, rejected, skipped, not_interested,
        closed."""
        return guard(tools.list_jobs)(status)

    @server.tool(annotations=read)
    def show_job(id: int) -> dict[str, Any]:
        """Everything about one job: fit reasons, keywords, ATS match, resume, recruiter,
        notes, tracking dates and the description."""
        return guard(tools.show_job)(id)

    @server.tool(annotations=read)
    def search_explore(query: str = "", filters: ExploreFilters | None = None) -> dict[str, Any]:
        """Search the Explore pool (listings from free job sites, not yet on the board,
        never scored). query: words that must all appear (title, company, location).
        filters: remote, contract, us_ok, pay_listed, posted_within_days, source,
        hide_on_board (default true), limit."""
        return guard(tools.search_explore)(query, filters)

    @server.tool(annotations=web)
    def add_listing(id: int) -> dict[str, Any]:
        """Put one Explore listing on the board: reads the full posting and scores it
        against the master resume (uses Claude; takes up to a minute)."""
        return guard(tools.add_listing)(id)

    @server.tool(annotations=web)
    def add_job(link: str = "", text: str = "") -> dict[str, Any]:
        """Add a job the user found: a link (Dice, LinkedIn, a careers page) and/or the
        job description's text. Reads and scores it (takes up to a minute)."""
        return guard(tools.add_job)(link, text)

    @server.tool(annotations=write)
    def tailor(id: int) -> dict[str, Any]:
        """Tailor the master resume for one job and run the ATS keyword check. Only
        rewords and reorders facts already in the master resume; never adds skills or
        experience. Takes a minute or two."""
        return guard(tools.tailor)(id)

    @server.tool(annotations=write)
    def mark(id: int, status: str, note: str = "") -> dict[str, Any]:
        """Record what happened with a job: applied (only after the user says they
        submitted it), replied, interviewing, offer, rejected, not_interested, closed.
        Dates for replies and interviews are kept for the stats. Optional note."""
        return guard(tools.mark)(id, status, note)

    @server.tool(annotations=write)
    def followed_up(id: int, snooze_days: int = 0) -> dict[str, Any]:
        """The user followed up on an application (sets the next follow-up date), or,
        with snooze_days, wants to wait that many business days first."""
        return guard(tools.followed_up)(id, snooze_days)

    @server.tool(annotations=read)
    def stats() -> dict[str, Any]:
        """Applications, answers and interviews: in total, this week and per job source."""
        return guard(tools.stats)()

    return server


def serve(cfg: Config, ask: Any) -> None:
    """Run the stdio server until Claude closes it."""
    app = App(cfg, ask, say=lambda _m: None)
    listings = explore.ListingStore(explore.store_path(cfg))
    try:
        build_server(Tools(app, listings)).run()
    finally:
        listings.close()
        app.close()


# --- connecting Claude Desktop and Claude Code -----------------------------------------


def desktop_config_path() -> Path:
    return (
        Path.home() / "Library" / "Application Support" / "Claude" / ("claude_desktop_config.json")
    )


def server_entry(cfg: Config) -> dict[str, Any]:
    """How Claude starts this server. Claude Desktop starts it with a bare PATH, so the
    folders holding python and claude go along."""
    dirs = [str(Path(sys.executable).parent)]
    claude = shutil.which("claude")
    if claude:
        dirs.append(str(Path(claude).parent))
    dirs += ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
    return {
        "command": sys.executable,
        "args": ["-m", "jobhunt.cli", "mcp"],
        "env": {"JOBHUNT_HOME": str(cfg.root), "PATH": ":".join(dict.fromkeys(dirs))},
    }


def claude_code_command(cfg: Config) -> str:
    entry = server_entry(cfg)
    env = " ".join(f"--env {k}={shlex.quote(v)}" for k, v in entry["env"].items())
    run = " ".join(shlex.quote(x) for x in [entry["command"], *entry["args"]])
    return f"claude mcp add --transport stdio --scope user {env} {NAME} -- {run}"


def install_desktop(cfg: Config, path: Path | None = None) -> dict[str, Any]:
    """Add (or update) the "jobhunt" server in Claude Desktop's settings. The old file is
    copied to .bak first; every other server and setting is kept as it was."""
    path = path or desktop_config_path()
    data: dict[str, Any] = {}
    backup = None
    if path.exists():
        raw = path.read_text()
        try:
            data = json.loads(raw) if raw.strip() else {}
        except ValueError as exc:
            raise ValueError(
                f"{path} isn't valid JSON ({exc}); fix it by hand, then try again. "
                "Nothing was changed."
            ) from exc
        if not isinstance(data, dict):
            raise ValueError(f"{path} isn't a JSON object; nothing was changed.")
        backup = path.with_name(path.name + ".bak")
        shutil.copy2(path, backup)
    servers = data.get("mcpServers")
    if servers is None:
        servers = data["mcpServers"] = {}
    if not isinstance(servers, dict):
        raise ValueError(f"mcpServers in {path} isn't an object; nothing was changed.")
    replaced = NAME in servers
    servers[NAME] = server_entry(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, path)
    return {"path": str(path), "backup": str(backup) if backup else None, "updated": replaced}


def _has_server(path: Path, key: str = "mcpServers") -> bool:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return False
    servers = data.get(key) if isinstance(data, dict) else None
    return isinstance(servers, dict) and NAME in servers


def status(cfg: Config, *, desktop: Path | None = None, code: Path | None = None) -> dict[str, Any]:
    """For the board's Settings: is Claude connected, and how to connect it."""
    try:
        import mcp  # noqa: F401

        sdk = True
    except ImportError:
        sdk = False
    return {
        "sdk": sdk,
        "desktop": _has_server(desktop or desktop_config_path()),
        "code": _has_server(code or Path.home() / ".claude.json"),
        "install": "jobhunt mcp --install",
        "code_command": claude_code_command(cfg),
        "tools": [
            "today",
            "list_jobs",
            "show_job",
            "search_explore",
            "add_listing",
            "add_job",
            "tailor",
            "mark",
            "followed_up",
            "stats",
        ],
    }
