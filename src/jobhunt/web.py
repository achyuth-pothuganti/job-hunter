"""The board: a local web UI for Job Hunter. Run: jobhunt ui

Only this Mac can reach it: it listens on 127.0.0.1, accepts only localhost Host headers
(no DNS-rebinding), and every /api call needs a random key that only the page served here
knows (other websites can't read or change your jobs). Slow work (searching, scoring,
tailoring) runs one task at a time in the background; the page polls its progress.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import threading
import traceback
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from jobhunt import (
    alerts,
    claude_mcp,
    config,
    contacts,
    crawl,
    daily,
    discover,
    explore,
    fill,
    h1b,
    mail,
    opt,
    outreach,
    posts,
    resume,
    settings_file,
    signals,
    today,
    tracking,
    weekplan,
    widen,
)
from jobhunt.app import MAX_IMPORT, App, ApplyBlocked, RunSummary
from jobhunt.db import STATUSES, Job
from jobhunt.llm import Ask, ClaudeCLI, LLMError
from jobhunt.posting import PostingError, Reader, board_job_link, fetch_api, from_text
from jobhunt.search import Scraper, has_job_type, is_remote

MAX_BODY = 1_000_000
STATIC = {"app.js": "text/javascript", "style.css": "text/css"}


# --- background tasks ------------------------------------------------------------------


@dataclass(slots=True)
class Task:
    id: int
    label: str
    state: str = "running"  # running | done | error
    messages: list[str] = field(default_factory=list)
    started: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    finished: str | None = None
    result: dict[str, Any] = field(default_factory=dict)
    cost_usd: float = 0.0


class Tasks:
    """One slow job at a time, each with its own App (own database connection)."""

    def __init__(self, make_app: Callable[[], tuple[App, ClaudeCLI | None]]) -> None:
        self._make_app = make_app
        self._lock = threading.Lock()
        self._next = 1
        self.current: Task | None = None

    def start(self, label: str, work: Callable[[App, Task], dict[str, Any]]) -> Task:
        with self._lock:
            if self.current and self.current.state == "running":
                raise Busy(f"Wait for '{self.current.label}' to finish.")
            task = Task(self._next, label)
            self._next += 1
            self.current = task
        thread = threading.Thread(target=self._run, args=(task, work), daemon=True)
        thread.start()
        return task

    def _run(self, task: Task, work: Callable[[App, Task], dict[str, Any]]) -> None:
        app, llm = self._make_app()
        app.say = lambda msg: task.messages.append(msg)
        try:
            task.result = work(app, task) or {}
            task.state = "done"
        except (LLMError, PostingError, ValueError, KeyError, FileNotFoundError) as exc:
            task.messages.append(f"Error: {exc.args[0] if exc.args else exc}")
            task.state = "error"
        except Exception:
            traceback.print_exc()
            task.messages.append("Error: something went wrong; see the terminal running jobhunt ui")
            task.state = "error"
        finally:
            task.cost_usd = llm.total_cost_usd if llm else 0.0
            task.finished = datetime.now().isoformat(timespec="seconds")
            app.close()

    def wait(self, timeout: float = 30) -> None:
        """Tests: wait for the current task."""
        import time

        end = time.monotonic() + timeout
        while self.current and self.current.state == "running" and time.monotonic() < end:
            time.sleep(0.02)


class Busy(Exception):
    pass


class HttpError(Exception):
    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status


# --- what the page sees ----------------------------------------------------------------


def _tailored_text(job: Job) -> str | None:
    if not job.resume_path:
        return None
    path = Path(job.resume_path).with_suffix(".txt")
    return path.read_text() if path.exists() else None


def apply_score(job: Job, cfg: config.Config) -> int | None:
    return job.ats_required if cfg.apply_on == "required" else job.ats


def card(job: Job, cfg: config.Config) -> dict[str, Any]:
    score = apply_score(job, cfg)
    return {
        "id": job.id,
        "title": job.title,
        "company": job.company,
        "location": job.location,
        "salary": job.salary,
        "fit": job.fit,
        "ats": job.ats,
        "ats_required": job.ats_required,
        "apply_score": score,
        "status": job.status,
        "applied": job.applied,
        "found": job.found,
        "site": job.site,
        "remote": is_remote(job),
        "contract": has_job_type(job, "contract"),
        "has_resume": bool(job.resume_path),
        "can_apply": bool(job.resume_path)
        and (score or 0) >= cfg.min_ats_to_apply
        and (score is not None or not cfg.min_ats_to_apply),
        "has_contact": bool(job.recruiter_email or job.recruiter_phone),
        "follow_up": (due := tracking.follow_up_due(job)) and due.isoformat(),
        "follow_ups": job.follow_ups,
        "replied": job.replied,
    }


def keyword_rows(job: Job, master_text: str, tailored: str | None) -> list[dict[str, Any]]:
    rows = []
    for kind, terms in (("required", job.keywords), ("preferred", job.preferred)):
        for term in terms:
            if tailored is not None and resume.contains_term(tailored, term):
                state = "tailored"  # in the resume you'd send
            elif resume.contains_term(master_text, term):
                state = "master"  # you have it, the tailored resume doesn't show it (re-tailor)
            else:
                state = "missing"
            rows.append({"term": term, "kind": kind, "state": state})
    return rows


def detail(job: Job, app: App) -> dict[str, Any]:
    tailored = _tailored_text(job)
    try:
        master_text = resume.to_text(app.master)
    except (FileNotFoundError, ValueError):
        master_text = ""
    notes = job.ats_notes or ""
    checks = [n.strip() for n in notes.split(";") if n.strip().startswith(("Check", "Removed"))]
    return card(job, app.cfg) | {
        "url": job.apply_url,
        "date_posted": job.date_posted,
        "job_type": job.job_type,
        "reasons": job.reasons,
        "watch_out": job.watch_out,
        "keywords": keyword_rows(job, master_text, tailored),
        "honesty_checks": checks,
        "recruiter_name": job.recruiter_name,
        "recruiter_email": job.recruiter_email,
        "recruiter_phone": job.recruiter_phone,
        "resume_file": Path(job.resume_path).name if job.resume_path else None,
        "tailored_text": tailored,
        "notes": job.notes,
        "description": job.description,
        "search": job.search,
        "min_ats": app.cfg.min_ats_to_apply,
        "apply_on": app.cfg.apply_on,
    }


def settings(cfg: config.Config) -> dict[str, Any]:
    return {
        "search_terms": cfg.search_terms,
        "locations": cfg.locations,
        "remote_only": cfg.remote_only,
        "job_type": cfg.job_type,
        "sites": cfg.sites,
        "min_fit_to_tailor": cfg.min_fit_to_tailor,
        "min_ats_to_apply": cfg.min_ats_to_apply,
        "apply_on": cfg.apply_on,
        "config_path": str(cfg.root / "config.yaml"),
    }


# --- the server ------------------------------------------------------------------------


def _board_key(root: Path) -> str:
    """The page's API key. Kept in a file (readable only by you) so a tab you
    already have open keeps working after the board restarts."""
    path = root / ".board-key"
    try:
        key = path.read_text().strip()
        if len(key) >= 32:
            return key
    except OSError:
        pass
    key = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key)
    return key


def _add_people(item: dict[str, Any], people: dict[str, list[dict[str, str]]]) -> None:
    found = people.get(item.get("company") or "")
    if found:
        item["contacts"] = found[: contacts.MAX_SHOWN]
        item["contacts_n"] = len(found)


class Board:
    def __init__(
        self,
        cfg: config.Config,
        ask_factory: Callable[[], Ask],
        *,
        reader_factory: Callable[[Ask], Reader] = Reader,
        reveal: Callable[[str], None] | None = None,
        scrape: Scraper | None = None,
        fetch: Callable[[str], str] | None = None,
    ) -> None:
        self.cfg = cfg
        self.token = _board_key(cfg.root)
        self._ask_factory = ask_factory
        self._reader_factory = reader_factory
        self._reveal = reveal or _reveal_in_finder
        self._scrape = scrape
        self._fetch = fetch
        self.last_apply_id: int | None = None
        self.origin = "http://127.0.0.1:8790"
        self.import_pause = 2.0  # seconds between job pages when adding many (tests: 0)
        self.app = App(cfg, ask_factory(), scrape=scrape, fetch=fetch, say=lambda _m: None)
        self._lock = threading.RLock()  # the board's own App: one request at a time
        self.tasks = Tasks(self._task_app)
        self.listings = explore.ListingStore(explore.store_path(cfg))
        self.contacts = contacts.ContactStore(contacts.path(cfg.root))
        self.posts = posts.PostStore(posts.path(cfg.root))
        self.h1b = h1b.H1BStore(h1b.path(cfg.root))
        self.downloads = Path.home() / "Downloads"  # tests: a temporary folder
        self.launch_agents: Path | None = None  # tests: a temporary folder
        self.launchctl: daily.Runner = daily._launchctl
        self.claude_desktop: Path | None = None  # tests: Claude Desktop's settings file
        self.claude_code: Path | None = None  # tests: Claude Code's settings file
        self.mail_connect: mail.Connect = mail.gmail  # tests: a fake mail server

    def _task_app(self) -> tuple[App, ClaudeCLI | None]:
        ask = self._ask_factory()
        app = App(self.cfg, ask, scrape=self._scrape, fetch=self._fetch)
        return app, ask if isinstance(ask, ClaudeCLI) else None

    def close(self) -> None:
        self.app.close()
        self.listings.close()
        self.contacts.close()
        self.posts.close()
        self.h1b.close()

    # --- routes --------------------------------------------------------------------------

    def handle(self, method: str, path: str, body: dict[str, Any]) -> Any:
        parts = [p for p in path.split("/") if p][1:]  # drop "api"
        with self._lock:
            match method, parts:
                case "GET", ["state"]:
                    return self.state()
                case "GET", ["jobs", job_id]:
                    return self.detail(self._job(job_id))
                case "POST", ["jobs", job_id, "status"]:
                    return self.set_status(self._job(job_id), body)
                case "POST", ["jobs", job_id, "followup"]:
                    return self.follow_up(self._job(job_id), body)
                case "GET", ["today"]:
                    return self.with_contacts(
                        today.build(
                            self.app, self.listings,
                            schedule=daily.schedule_status(self.launch_agents),
                        )
                    )  # fmt: skip
                case "GET", ["contacts"]:
                    return self.contacts_state()
                case "POST", ["contacts", "import"]:
                    return self.contacts_import(body)
                case "POST", ["contacts", "forget"]:
                    self.contacts.forget()
                    return self.contacts_state()
                case "GET", ["posts"]:
                    return self.posts_state()
                case "POST", ["posts"]:
                    return self.post_save(body)
                case "POST", ["posts", post_id, "mark"]:
                    try:
                        self.posts.mark(self._post_id(post_id), str(body.get("status") or ""))
                    except ValueError as exc:
                        raise HttpError(HTTPStatus.BAD_REQUEST, str(exc)) from exc
                    return self.posts_state()
                case "POST", ["posts", post_id, "remove"]:
                    self.posts.remove(self._post_id(post_id))
                    return self.posts_state()
                case "POST", ["posts", post_id, "add"]:
                    return self.post_add(self._post_id(post_id))
                case "GET", ["opt"]:
                    return opt.clock(opt.load(self.cfg.root))
                case "POST", ["opt"]:
                    return self._opt(lambda: opt.update(self.cfg.root, body))
                case "POST", ["opt", "jobs"]:
                    return self._opt(
                        lambda: opt.add_job(
                            self.cfg.root, str(body.get("employer") or ""),
                            str(body.get("start") or ""), str(body.get("end") or ""),
                        )
                    )  # fmt: skip
                case "POST", ["opt", "jobs", index]:
                    if not index.isdigit():
                        raise HttpError(HTTPStatus.NOT_FOUND, "No such job.")
                    return self._opt(lambda: opt.change_job(self.cfg.root, int(index), body))
                case "POST", ["opt", "everify"]:
                    company = str(body.get("company") or "")
                    self._opt(lambda: opt.set_everify(
                        self.cfg.root, company, str(body.get("answer") or "")
                    ))  # fmt: skip
                    return {"everify": opt.everify_for(opt.load(self.cfg.root), company)}
                case "POST", ["week"]:
                    return self._week(lambda: weekplan.save_week(self.cfg.root, body))
                case "POST", ["week", "skip"]:
                    return self._week(lambda: weekplan.skip_week(self.cfg.root))
                case "GET", ["widen"]:
                    return self.widen_state()
                case "POST", ["widen", "download"]:
                    return self.widen_download()
                case "POST", ["widen"]:
                    return self.widen(body)
                case "POST", ["widen", "add"]:
                    return self.widen_add(body)
                case "GET", ["h1b"]:
                    return self.h1b_state()
                case "POST", ["h1b", "import"]:
                    return self.h1b_import()
                case "GET", ["outreach"]:
                    return {"log": self.contacts.outreach()}
                case "POST", ["jobs", job_id, "outreach", "draft"]:
                    return self.outreach_draft(self._job(job_id), body)
                case "POST", ["outreach"]:
                    return self.outreach_log(body)
                case "POST", ["outreach", entry_id, "mark"]:
                    return self.outreach_mark(entry_id, body)
                case "POST", ["outreach", entry_id, "remove"]:
                    if entry_id.isdigit():
                        self.contacts.remove_entry(int(entry_id))
                    return {"log": self.contacts.outreach()}
                case "POST", ["daily", "run"]:
                    return self.daily_run()
                case "POST", ["daily", "schedule"]:
                    return self.daily_schedule(body)
                case "GET", ["alerts"]:
                    return alerts.status(self.cfg.root, self.launch_agents)
                case "POST", ["alerts"]:
                    return self.alerts_schedule(body)
                case "POST", ["alerts", "searches"]:
                    return self.alerts_save(body)
                case "POST", ["alerts", "searches", "remove"]:
                    alerts.remove_search(self.cfg.root, str(body.get("name") or ""))
                    return alerts.status(self.cfg.root, self.launch_agents)
                case "GET", ["alerts", "searches", name]:
                    return self.alerts_page(name)
                case "POST", ["jobs", job_id, "note"]:
                    return self.add_note(self._job(job_id), body)
                case "POST", ["jobs", job_id, "apply"]:
                    return self.apply(self._job(job_id))
                case "POST", ["jobs", job_id, "reveal"]:
                    return self.reveal(self._job(job_id))
                case "POST", ["jobs", job_id, "tailor"]:
                    return self.tailor(self._job(job_id))
                case "POST", ["jobs", job_id, "score"]:
                    return self.rescore(self._job(job_id))
                case "POST", ["add"]:
                    return self.add(body)
                case "POST", ["run"]:
                    return self.run()
                case "GET", ["resume"]:
                    return self.resume()
                case "POST", ["resume", "skills"]:
                    return self.add_skill(body)
                case "POST", ["resume", "skills", "remove"]:
                    return self.remove_skill(body)
                case "POST", ["fill"]:
                    return self.fill(body)
                case "GET", ["answers"]:
                    return self.answers()
                case "POST", ["answers"]:
                    return self.save_answers(body)
                case "POST", ["extension"]:
                    return self.show_extension()
                case "GET", ["explore"]:
                    return self.explore_state()
                case "GET", ["explore", listing_id]:
                    return self.explore_one(listing_id)
                case "POST", ["explore", "search"]:
                    return self.explore_search(body)
                case "POST", ["explore", "refresh"]:
                    return self.explore_refresh(body)
                case "POST", ["explore", "add"]:
                    return self.explore_add(body)
                case "POST", ["explore", "import"]:
                    return self.explore_import(body)
                case "GET", ["adzuna"]:
                    return explore.load_adzuna(self.cfg.root).public()
                case "POST", ["adzuna"]:
                    return self.save_adzuna(body)
                case "GET", ["connections"]:
                    return self.connections()
                case "GET", ["settings"]:
                    return self.settings_page()
                case "POST", ["settings"]:
                    return self.save_settings(body)
                case "GET", ["mail"]:
                    return mail.public(self.cfg.root)
                case "POST", ["mail"]:
                    return self.save_mail(body)
                case "POST", ["mail", "forget"]:
                    mail.forget(self.cfg.root)
                    return mail.public(self.cfg.root)
                case "POST", ["mail", "check"]:
                    return self.check_mail()
                case "POST", ["suggestions", row_id, "accept"]:
                    return self.accept_suggestion(row_id)
                case "POST", ["suggestions", row_id, "dismiss"]:
                    return self.dismiss_suggestion(row_id)
                case "GET", ["companies"]:
                    return self.companies_state()
                case "POST", ["companies"]:
                    return self.add_company(body)
                case "POST", ["companies", "remove"]:
                    return self.remove_company(body)
                case "DELETE", ["companies"]:
                    return self.remove_company(body)
                case "POST", ["companies", "seed"]:
                    return self.find_more_companies(body)
        raise HttpError(HTTPStatus.NOT_FOUND, "No such action.")

    def _job(self, job_id: str) -> Job:
        if not job_id.isdigit():
            raise HttpError(HTTPStatus.NOT_FOUND, "No such job.")
        job = self.app.store.get(int(job_id))
        if job is None:
            raise HttpError(HTTPStatus.NOT_FOUND, f"No job #{job_id}.")
        return job

    def state(self) -> dict[str, Any]:
        jobs = self.app.store.list()
        task = self.tasks.current
        try:
            master = self.app.master
            who = {"name": master.get("name"), "headline": master.get("headline")}
        except (FileNotFoundError, ValueError):
            who = None
        return {
            "jobs": [card(j, self.cfg) for j in jobs],
            "statuses": list(STATUSES),
            "settings": settings(self.cfg),
            "resume": who,
            "task": asdict(task) if task else None,
        }

    def set_status(self, job: Job, body: dict[str, Any]) -> dict[str, Any]:
        status = str(body.get("status", ""))
        if status not in STATUSES:
            raise HttpError(HTTPStatus.BAD_REQUEST, f"Unknown status '{status}'.")
        assert job.id is not None
        try:
            updated = self.app.mark(job.id, status)
        except ApplyBlocked as exc:
            raise HttpError(HTTPStatus.CONFLICT, str(exc)) from exc
        return self.detail(updated)

    def add_note(self, job: Job, body: dict[str, Any]) -> dict[str, Any]:
        note = str(body.get("note", "")).strip()
        if not note:
            raise HttpError(HTTPStatus.BAD_REQUEST, "The note is empty.")
        assert job.id is not None
        stamped = f"{datetime.now():%b %d}: {note[:2000]}"
        return self.detail(self.app.mark(job.id, job.status, stamped))

    def follow_up(self, job: Job, body: dict[str, Any]) -> dict[str, Any]:
        """You followed up, or want to wait: {"action": "done"} or {"action": "snooze"}."""
        assert job.id is not None
        action = body.get("action")
        if action not in ("done", "snooze"):
            raise HttpError(HTTPStatus.BAD_REQUEST, "Say done or snooze.")
        try:
            updated = self.app.followed_up(job.id, snooze_days=3 if action == "snooze" else 0)
        except ValueError as exc:
            raise HttpError(HTTPStatus.CONFLICT, str(exc)) from exc
        return self.detail(updated)

    # --- the morning run -----------------------------------------------------------------

    def daily_run(self) -> dict[str, Any]:
        def work(app: App, task: Task) -> dict[str, Any]:
            report = daily.run(
                app,
                self.listings,
                fetch=self._fetch,
                say=task.messages.append,
                mail_connect=self.mail_connect,
            )
            task.messages += report.lines[:1]  # the headline; the rest was said as it ran
            if not report.ok:
                raise ValueError("the morning run didn't finish; see the messages above")
            return {"today": True}

        return self._start("Morning run", work)

    def daily_schedule(self, body: dict[str, Any]) -> dict[str, Any]:
        try:
            if body.get("on"):
                return daily.schedule_on(
                    self.cfg,
                    str(body.get("time") or daily.DEFAULT_TIME),
                    agents=self.launch_agents,
                    run=self.launchctl,
                )
            return daily.schedule_off(agents=self.launch_agents, run=self.launchctl)
        except (ValueError, RuntimeError) as exc:
            raise HttpError(HTTPStatus.BAD_REQUEST, str(exc)) from exc

    def alerts_schedule(self, body: dict[str, Any]) -> dict[str, Any]:
        try:
            return alerts.schedule(
                self.cfg, bool(body.get("on")),
                int(body.get("from", alerts.FROM_HOUR)), int(body.get("to", alerts.TO_HOUR)),
                agents=self.launch_agents, run=self.launchctl,
            )  # fmt: skip
        except (TypeError, ValueError, RuntimeError) as exc:
            raise HttpError(HTTPStatus.BAD_REQUEST, str(exc)) from exc

    def alerts_save(self, body: dict[str, Any]) -> dict[str, Any]:
        """Save the Explore search on screen; only listings after now count as new."""
        try:
            alerts.add_search(
                self.cfg.root, str(body.get("name") or ""), body.get("filters"),
                body.get("page"), self.listings.max_id(),
            )  # fmt: skip
        except ValueError as exc:
            raise HttpError(HTTPStatus.BAD_REQUEST, str(exc)) from exc
        return alerts.status(self.cfg.root, self.launch_agents)

    def alerts_page(self, name: str) -> dict[str, Any]:
        """The page state of a saved search (the notification's link opens it)."""
        wanted = unquote(name)
        for s in alerts.load(self.cfg.root)["searches"]:
            if s.get("name") == wanted:
                return {"name": wanted, "page": s.get("page") or {}, "filters": s["filters"]}
        raise HttpError(HTTPStatus.NOT_FOUND, "No saved search by that name.")

    def apply(self, job: Job) -> dict[str, Any]:
        """Check your rule, show the resume in Finder; the page opens the posting itself."""
        try:
            self.app.check_can_apply(job)
        except ApplyBlocked as exc:
            raise HttpError(HTTPStatus.CONFLICT, str(exc)) from exc
        if job.resume_path:
            self._reveal(job.resume_path)
        self.last_apply_id = job.id  # the Fill helper's default job
        return {"url": job.apply_url}

    def reveal(self, job: Job) -> dict[str, Any]:
        if not job.resume_path:
            raise HttpError(HTTPStatus.CONFLICT, "No tailored resume yet.")
        path = Path(job.resume_path).resolve()
        if not path.is_relative_to(self.cfg.tailored_dir.resolve()) or not path.exists():
            raise HttpError(HTTPStatus.CONFLICT, "The resume file isn't there any more.")
        self._reveal(str(path))
        return {"ok": True}

    # --- the Fill application helper ---------------------------------------------------

    def fill(self, body: dict[str, Any]) -> dict[str, Any]:
        """What the Chrome extension fills in. It never submits; you do."""
        jobs = self.app.store.list(["ready", "scored", "applied", "interviewing"])
        ready = [
            {"id": j.id, "label": f"#{j.id} {j.company or ''}: {j.title}"[:90]}
            for j in jobs
            if j.status == "ready"
        ]
        job = None
        if str(body.get("job_id") or "").isdigit():
            job = self.app.store.get(int(body["job_id"]))
        if job is None:
            urls = [str(body.get("url") or ""), str(body.get("frame_url") or "")]
            job = fill.match_job(jobs, urls)
        if job is None and self.last_apply_id is not None:
            job = self.app.store.get(self.last_apply_id)
        base: dict[str, Any] = {"jobs": ready, "board": self.origin}
        base |= fill.load_options(self.cfg.root)
        if job is None:
            return base | {"needs_pick": True}
        base["job"] = {"id": job.id, "label": f"#{job.id} {job.company or ''}: {job.title}"}
        try:
            self.app.check_can_apply(job)
        except ApplyBlocked as exc:
            return base | {"blocked": str(exc)}
        master = self.app.master
        try:
            resume_file = fill.resume_file(job, master, self.cfg.tailored_dir)
        except FileNotFoundError as exc:
            return base | {"blocked": str(exc)}
        return base | {
            "profile": fill.profile(master),
            "answers": fill.load_answers(self.cfg.root),
            "resume": resume_file,
        }

    def answers(self) -> dict[str, Any]:
        values = fill.load_answers(self.cfg.root)
        return {
            "fields": [
                {"key": k, "label": label, "hint": hint, "value": values[k]}
                for k, label, hint in fill.ANSWER_FIELDS
            ],
            "options": fill.load_options(self.cfg.root),
        }

    def save_answers(self, body: dict[str, Any]) -> dict[str, Any]:
        if isinstance(body.get("answers"), dict):
            fill.save_answers(self.cfg.root, body["answers"])
        if isinstance(body.get("options"), dict):
            fill.save_options(self.cfg.root, body["options"])
        return self.answers()

    def show_extension(self) -> dict[str, Any]:
        path = fill.write_extension(self.cfg.root, self.origin, self.token)
        self._reveal(str(path))
        return {"path": str(path)}

    # --- Explore: many listings, filtered by you, scored only when added -----------------

    def explore_state(self) -> dict[str, Any]:
        """Explore's page: everything but the listings (those come 50 at a time)."""
        has_resume = self.listings.use_resume(explore.your_resume(self.cfg))
        self.listings.use_agencies(signals.load_agencies(self.cfg.root))
        az = explore.load_adzuna(self.cfg.root)
        return {
            "count": self.listings.count(),
            "last": self.listings.last_refresh(),
            "sources": explore.SOURCES,
            "terms": self.cfg.search_terms,
            "has_resume": has_resume,
            "adzuna": az.public(),
            "adzuna_per_refresh": min(explore.ADZUNA_PAGES, az.calls_left),
            "companies_watched": len(explore.watched_boards(self.cfg, self.listings)),
        }

    def explore_search(self, body: dict[str, Any]) -> dict[str, Any]:
        """A page of listings for what you picked (search text, filters, sort), with the
        people you know at each company."""
        filters = explore.Filters.from_dict(body)
        on_board = {j.url: j.id for j in self.app.store.list() if j.id is not None}
        try:
            offset = max(0, int(body.get("offset") or 0))
            limit = max(1, min(100, int(body.get("limit") or 50)))
        except (TypeError, ValueError) as exc:
            raise HttpError(HTTPStatus.BAD_REQUEST, "offset and limit must be numbers") from exc
        names = self.listings.company_names()
        people = self.contacts.at(names) if self.has_contacts() else {}
        filed = self.h1b.matches(names) if self.h1b.has_data() else {}
        got = self.listings.search(
            filters, on_board=on_board, offset=offset, limit=limit, known=people.keys(),
            filed=filed.keys(),
        )  # fmt: skip
        for item in got["items"]:
            _add_people(item, people)
            if item["company"] in filed:
                item["h1b"] = {
                    "lca": filed[item["company"]][0],
                    "new_ok": filed[item["company"]][1],
                }
        got["has_contacts"] = bool(people) or self.has_contacts()
        got["has_h1b"] = bool(filed)
        return got

    def detail(self, job: Job) -> dict[str, Any]:
        """A job for the drawer, with the people you know at its company and what you've
        sent them."""
        people = self.contacts.at([job.company or ""]).get(job.company or "", [])
        h1b_ready = self.h1b.has_data()
        opt_data = opt.load(self.cfg.root)
        return detail(job, self.app) | {
            "h1b": self.h1b.summary(job.company or "", job.title, h1b.state_of(job.location or ""))
            if h1b_ready
            else None,
            "h1b_ready": h1b_ready,
            "stem_opt": bool(opt_data["start"]) and opt_data["stem"],
            "everify": opt.everify_for(opt_data, job.company or ""),
            "everify_page": opt.SOURCES["everify"],
            "people": people,
            "outreach": self.contacts.outreach(job_id=job.id, company=job.company or ""),
            "my_name": self._my_name(),
        }

    def _my_name(self) -> str:
        try:
            return str(self.app.master.get("name") or "").strip().title()
        except (FileNotFoundError, ValueError):
            return ""

    def outreach_draft(self, job: Job, body: dict[str, Any]) -> dict[str, Any]:
        """A message to someone at this job's company, for you to edit and send yourself.
        ai: Claude writes it from your resume and the posting; otherwise a plain one."""
        person = {
            "name": str(body.get("name") or "")[:120],
            "position": str(body.get("position") or "")[:120],
        }
        if not person["name"].strip():
            raise HttpError(HTTPStatus.BAD_REQUEST, "Who is it for? Give their name.")
        how, own = str(body.get("how") or ""), str(body.get("own") or "")
        me = self._my_name()
        if not body.get("ai"):
            return outreach.plain(job, person, how=how, own=own, me=me) | {"note": ""}
        try:
            master = self.app.master
        except (FileNotFoundError, ValueError) as exc:
            raise HttpError(HTTPStatus.CONFLICT, "Add your resume first (jobhunt resume).") from exc
        with self._lock:
            try:
                return outreach.draft(self.app.ask, job, person, master, how=how, own=own, me=me)
            except LLMError as exc:
                raise HttpError(HTTPStatus.BAD_GATEWAY, f"Claude couldn't draft it: {exc}") from exc

    def outreach_log(self, body: dict[str, Any]) -> dict[str, Any]:
        job_id = body.get("job_id")
        try:
            entry = self.contacts.log_sent(
                str(body.get("name") or ""),
                str(body.get("company") or ""),
                url=str(body.get("url") or ""),
                job_id=int(job_id) if str(job_id or "").isdigit() else None,
                how=str(body.get("how") or ""),
            )
        except ValueError as exc:
            raise HttpError(HTTPStatus.BAD_REQUEST, str(exc)) from exc
        return {"entry": entry, "log": self.contacts.outreach()}

    def outreach_mark(self, entry_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if not entry_id.isdigit():
            raise HttpError(HTTPStatus.NOT_FOUND, "No such message.")
        try:
            entry = self.contacts.mark(int(entry_id), str(body.get("what") or ""))
        except ValueError as exc:
            raise HttpError(HTTPStatus.BAD_REQUEST, str(exc)) from exc
        except KeyError as exc:
            raise HttpError(HTTPStatus.NOT_FOUND, "No such message.") from exc
        return {"entry": entry, "log": self.contacts.outreach()}

    # --- hiring posts you saved (posts.py) -------------------------------------------------

    def _post_id(self, raw: str) -> int:
        if not raw.isdigit() or self.posts.get(int(raw)) is None:
            raise HttpError(HTTPStatus.NOT_FOUND, "That post is gone.")
        return int(raw)

    def posts_state(self) -> dict[str, Any]:
        items = self.posts.list()
        people = self.contacts.at(p["read"]["company"] for p in items) if items else {}
        for p in items:
            p["company"] = p["read"]["company"]
            _add_people(p, people)
        return {"posts": items, "counts": self.posts.counts()}

    def post_save(self, body: dict[str, Any]) -> dict[str, Any]:
        """A post from the Chrome helper (the one you picked on your screen) or pasted here."""
        try:
            post = posts.Post.from_dict(body, "pasted" if body.get("pasted") else "linkedin")
        except ValueError as exc:
            raise HttpError(HTTPStatus.BAD_REQUEST, str(exc)) from exc
        saved, new = self.posts.save(post)
        return {"post": saved, "new": new, "counts": self.posts.counts()}

    def post_add(self, post_id: int) -> dict[str, Any]:
        """The post's job onto your board: its job link is read when it has one, else the
        post's own text is the description. Then it's scored like any job."""
        post = self.posts.get(post_id) or {}
        link = next((u for u in post["read"]["links"] if posts.job_link(u)), "")
        by = f"Posted by {post['author']}" if post.get("author") else "A hiring post"
        if post.get("headline"):
            by += f" ({post['headline']})"
        text = f"{by}:\n\n{post['text']}"
        return self.add(
            {"link": link, "text": text},
            label="Add a job from a post",
            shortest=60,
            then=lambda job: self.posts.mark(post_id, "added", job.id),
        )

    # --- the OPT clock (opt.py) -----------------------------------------------------------

    def _opt(self, change: Callable[[], Any]) -> dict[str, Any]:
        try:
            change()
        except ValueError as exc:
            raise HttpError(HTTPStatus.BAD_REQUEST, str(exc)) from exc
        except KeyError as exc:
            raise HttpError(HTTPStatus.NOT_FOUND, "No such job.") from exc
        return opt.clock(opt.load(self.cfg.root))

    # --- H-1B records (h1b.py): files you download, imported here -------------------------

    def h1b_state(self) -> dict[str, Any]:
        return self.h1b.status() | {
            "waiting": [f.name for f in h1b.downloads(self.downloads)],
        }

    def h1b_import(self) -> dict[str, Any]:
        """Import the DOL and USCIS files in your Downloads folder (a big .xlsx takes minutes)."""
        files = h1b.downloads(self.downloads)
        if not files:
            raise HttpError(
                HTTPStatus.NOT_FOUND,
                "No H-1B files in your Downloads folder. Download LCA_Disclosure_Data_FY....xlsx "
                "from the Labor Department and the USCIS Employer Data Hub .csv first.",
            )

        def work(app: App, task: Task) -> dict[str, Any]:
            store = h1b.H1BStore(h1b.path(self.cfg.root))  # its own connection: a long job
            try:
                for f in files:
                    task.messages.append(f"Importing {f.name} (a big file takes a few minutes)...")
                    task.messages.append(store.import_file(f, say=task.messages.append))
            finally:
                store.close()
            return {"files": len(files)}

        return self._start("Import H-1B records", work)

    # --- The week's plan (weekplan.py) ------------------------------------------------

    def week_card(self) -> dict[str, Any]:
        sent = [e["sent"] for e in self.contacts.outreach()]
        return weekplan.card(weekplan.load(self.cfg.root), self.app.store.list(), sent)

    def _week(self, change: Callable[[], Any]) -> dict[str, Any]:
        try:
            change()
        except ValueError as exc:
            raise HttpError(HTTPStatus.BAD_REQUEST, str(exc)) from exc
        return self.week_card()

    # --- Widen my search (widen.py): related titles from O*NET, counted in Explore -------

    def widen_state(self) -> dict[str, Any]:
        return {"ready": widen.ready(self.cfg.root), "terms": list(self.cfg.search_terms),
                "credit": widen.CREDIT, "evidence": widen.EVIDENCE}  # fmt: skip

    def widen_download(self) -> dict[str, Any]:
        """O*NET's files, once (about 7 MB), from onetcenter.org."""
        fetch = self._fetch or discover.polite(
            lambda url: fetch_api(url, limit=40_000_000, timeout=60)
        )

        def work(app: App, task: Task) -> dict[str, Any]:
            task.messages.append("Downloading O*NET's occupation files (about 7 MB)...")
            try:
                widen.download(self.cfg.root, fetch)
            except (PostingError, ValueError, OSError) as exc:
                raise ValueError(f"Couldn't download O*NET's files: {exc}") from exc
            task.messages.append("Done: related titles are ready.")
            return {"ready": True}

        return self._start("Download O*NET", work)

    def widen(self, body: dict[str, Any]) -> dict[str, Any]:
        term = " ".join(str(body.get("term") or "").split())[:100]
        if not term:
            raise HttpError(HTTPStatus.BAD_REQUEST, "Which job title?")
        if not widen.ready(self.cfg.root):
            raise HttpError(HTTPStatus.CONFLICT, "Download O*NET's files first.")
        try:
            return widen.suggest(widen.load(self.cfg.root), term, self.cfg.search_terms,
                                 self.listings, str(body.get("code") or ""))  # fmt: skip
        except KeyError as exc:
            raise HttpError(HTTPStatus.NOT_FOUND, "No such occupation.") from exc

    def widen_add(self, body: dict[str, Any]) -> dict[str, Any]:
        """Add a title to your search terms (Settings, Search), for the next run."""
        title = " ".join(str(body.get("title") or "").split())[:80]
        if not title:
            raise HttpError(HTTPStatus.BAD_REQUEST, "Which title?")
        terms = list(self.cfg.search_terms)
        if title.lower() not in {t.lower() for t in terms}:
            self.save_settings({"values": {"search_terms": [*terms, title]}})
        return {"terms": list(self.cfg.search_terms)}

    def has_contacts(self) -> bool:
        return self.contacts.count()["with_company"] > 0

    def with_contacts(self, state: dict[str, Any]) -> dict[str, Any]:
        """Today's jobs, each with the people you know at its company."""
        clock = opt.clock(opt.load(self.cfg.root))
        state["opt"] = clock if clock["on"] else None
        state["week"] = self.week_card()
        me = self._my_name()
        state["people_due"] = [
            e | {"draft": outreach.nudge(e, me)} for e in self.contacts.nudges_due()
        ]
        lists = [state.get(k) or [] for k in ("follow_up", "ready", "almost", "tailor")]
        if self.has_contacts():
            people = self.contacts.at(i.get("company") or "" for items in lists for i in items)
            for items in lists:
                for item in items:
                    _add_people(item, people)
        return state

    def contacts_state(self) -> dict[str, Any]:
        return self.contacts.count() | {"export_change": contacts.EXPORT_CHANGE}

    def contacts_import(self, body: dict[str, Any]) -> dict[str, Any]:
        """LinkedIn's Connections.csv, as the page read it from the file you picked."""
        try:
            people = contacts.parse(str(body.get("text") or ""))
        except ValueError as exc:
            raise HttpError(HTTPStatus.BAD_REQUEST, str(exc)) from exc
        report = self.contacts.add(people)
        return self.contacts_state() | {"report": report.text()}

    def explore_one(self, listing_id: str) -> dict[str, Any]:
        item = self.listings.get(int(listing_id)) if listing_id.isdigit() else None
        if item is None:
            raise HttpError(HTTPStatus.NOT_FOUND, "That listing is gone (refresh Explore).")
        return {"id": item.id, "url": item.url, "description": item.description[:8000]}

    def explore_refresh(self, body: dict[str, Any]) -> dict[str, Any]:
        az = explore.load_adzuna(self.cfg.root)
        use_adzuna = bool(body.get("adzuna")) and az.ready
        calls = min(explore.ADZUNA_PAGES, az.calls_left) if use_adzuna else 0
        if use_adzuna and calls <= 0:
            raise HttpError(HTTPStatus.CONFLICT, "No Adzuna calls left in your budget.")
        indeed = body.get("indeed", True) is not False
        linkedin = body.get("linkedin") is True

        def work(app: App, task: Task) -> dict[str, Any]:
            task.messages.append(
                "Reading job sources (a few minutes). Nothing is scored, so this uses "
                "no AI."
                + (f" Adzuna: up to {calls} call(s)." if calls else "")
                + (" LinkedIn: at most 8 searches, a few seconds apart." if linkedin else "")
            )
            report = explore.refresh(
                self.cfg,
                self.listings,
                fetch=self._fetch,
                use_adzuna=use_adzuna,
                adzuna_calls=calls,
                board_jobs=app.store.list(),
                say=task.messages.append,
                scrape=self._scrape,
                indeed=indeed,
                linkedin=linkedin,
            )
            task.messages.append(report.text())
            task.messages += [f"Note: {e}" for e in report.errors]
            return {"new": report.new, "explore": True}

        return self._start("Refresh Explore", work)

    def explore_add(self, body: dict[str, Any]) -> dict[str, Any]:
        raw = body.get("ids")
        if not isinstance(raw, list) or not raw:
            raise HttpError(HTTPStatus.BAD_REQUEST, "Pick at least one listing.")
        ids = [int(x) for x in raw if str(x).isdigit()][:MAX_IMPORT]
        items = [x for x in (self.listings.get(i) for i in ids) if x is not None]
        if not items:
            raise HttpError(HTTPStatus.NOT_FOUND, "Those listings are gone (refresh Explore).")

        def work(app: App, task: Task) -> dict[str, Any]:
            task.messages.append(
                f"Adding {len(items)} job(s): each is read in full and scored against your resume."
            )
            result = app.add_listings(
                items, self._reader_factory(app.ask), pause=min(self.import_pause, 0.5)
            )
            task.messages.append(result.text())
            if result.stopped:
                task.messages.append(result.stopped)
            task.messages += [f"Couldn't add {f}" for f in result.failed[:5]]
            return {"added": result.added, "known": result.known}

        label = "Add 1 job" if len(items) == 1 else f"Add {len(items)} jobs"
        return self._start(f"{label} from Explore", work)

    def explore_import(self, body: dict[str, Any]) -> dict[str, Any]:
        """A results page sent by the browser extension (your own saved search on Dice,
        LinkedIn or Indeed): its jobs become Explore listings. No AI, nothing scored."""
        site = str(body.get("site") or "")
        if site not in SEARCH_SITES:
            raise HttpError(HTTPStatus.BAD_REQUEST, "Send a Dice, LinkedIn or Indeed search.")
        raw = body.get("items")
        if not isinstance(raw, list) or not raw:
            raise HttpError(HTTPStatus.BAD_REQUEST, "No jobs found on that page.")
        query = " ".join(str(body.get("query") or "").split())[:100]
        label = f"{site} search: {query}" if query else f"{site} search"
        items = [x for x in (sent_listing(e, label) for e in raw[:200]) if x is not None]
        if not items:
            raise HttpError(HTTPStatus.BAD_REQUEST, "None of those look like job links.")
        new, known, hidden = explore.add_found(self.cfg, self.listings, items)
        return {"sent": len(items), "new": new, "known": known, "hidden": hidden}

    def save_adzuna(self, body: dict[str, Any]) -> dict[str, Any]:
        try:
            return explore.update_adzuna(self.cfg.root, body).public()
        except ValueError as exc:
            raise HttpError(HTTPStatus.BAD_REQUEST, str(exc)) from exc

    # --- company career pages that Explore reads ---------------------------------------

    def companies_state(self) -> dict[str, Any]:
        """Every company career page Explore knows: config ones, active and inactive."""
        rows = {f"{r['portal']}:{r['slug']}": r for r in self.listings.companies(inactive=True)}
        entries = list(dict.fromkeys([*self.cfg.companies, *rows]))
        out = []
        for entry in entries:
            portal, slug = entry.split(":", 1)
            r = rows.get(entry, {})
            out.append(
                {
                    "portal": portal,
                    "portal_name": discover.PORTAL_NAMES.get(portal, portal),
                    "slug": slug,
                    "name": r.get("name") or slug,
                    "via": "config" if entry in self.cfg.companies else r.get("via", ""),
                    "added": r.get("added", ""),
                    "checked": r.get("checked", ""),
                    "jobs": r.get("jobs"),
                    "status": r.get("status", "active"),
                    "misses": r.get("misses", 0),
                }
            )
        out.sort(key=lambda c: (c["status"] != "active", c["name"].lower()))
        return {
            "companies": out,
            "active": sum(1 for c in out if c["status"] == "active"),
            "queued": self.listings.pending_seeds_count(),
            "last_seed": self.listings.get_meta("last_seed") or "",
            "portals": discover.PORTAL_NAMES,
        }

    def find_more_companies(self, body: dict[str, Any]) -> dict[str, Any]:
        """Look in Common Crawl for more company job boards (a background task)."""
        fetch = self._fetch

        def work(app: App, task: Task) -> dict[str, Any]:
            task.messages.append(
                "Looking in Common Crawl's public index for company job boards, then checking "
                "a few hundred of them (several minutes; no AI, nothing logs in)."
            )
            report = crawl.seed(
                self.listings,
                fetch=fetch,
                crawls=int(body.get("crawls") or 1),
                pages=int(body.get("pages") or 1),
                check=int(body.get("check") or 200),
                say=task.messages.append,
            )
            task.messages.append(report.text())
            task.messages += [f"Note: {e}" for e in report.errors[:3]]
            return {"companies": True, "found": sum(report.found.values())}

        return self._start("Find more company career pages", work)

    def add_company(self, body: dict[str, Any]) -> dict[str, Any]:
        text = str(body.get("url") or body.get("text") or "").strip()[:500]
        if not text:
            raise HttpError(HTTPStatus.BAD_REQUEST, "Paste a careers link or type a company name.")
        fetch = self._fetch or explore._fetch_big

        def work(app: App, task: Task) -> dict[str, Any]:
            task.messages.append(
                f"Looking for {text}'s job board (the hiring systems Job Hunter knows, then "
                "the site's own sitemap)..."
            )
            try:
                found = discover.find_from_text(text, fetch)
            except discover.Unsure as exc:
                raise ValueError(f"A job site didn't answer ({exc}). Try again later.") from exc
            except (ValueError, LookupError) as exc:
                raise ValueError(str(exc)) from exc
            if not found:
                raise ValueError(
                    f"Couldn't find a job board for {text}. Paste the link of its careers "
                    "page (or of one of its job postings) instead."
                )
            added = [f for f in found if self.listings.watch(f.portal, f.slug, f.name, "you")]
            for f in found:
                if f in added:
                    task.messages.append(f"Watching {f.label()}: read on every refresh.")
                else:
                    task.messages.append(f"Already watching {f.label()}.")
            return {"companies": True, "added": len(added)}

        return self._start(f"Find {text[:40]}'s career page", work)

    def remove_company(self, body: dict[str, Any]) -> dict[str, Any]:
        portal, slug = str(body.get("portal") or ""), str(body.get("slug") or "")
        if f"{portal}:{slug}" in self.cfg.companies:
            raise HttpError(
                HTTPStatus.CONFLICT,
                "That one is listed under companies in config.yaml: remove it there.",
            )
        if not self.listings.ignore(portal, slug):
            raise HttpError(HTTPStatus.NOT_FOUND, "Not a watched career page.")
        return self.companies_state()

    # --- connections (Settings) ----------------------------------------------------------

    def connections(self) -> dict[str, Any]:
        return {
            "gmail": mail.public(self.cfg.root),
            "adzuna": explore.load_adzuna(self.cfg.root).public(),
            "claude": claude_mcp.status(
                self.cfg, desktop=self.claude_desktop, code=self.claude_code
            ),
        }

    def settings_page(self) -> dict[str, Any]:
        return {
            "values": settings_file.values(self.cfg),
            "job_types": list(config.JOB_TYPES),
            "path": str(self.cfg.root / "config.yaml"),
            "schedule": daily.schedule_status(self.launch_agents),
        }

    def save_settings(self, body: dict[str, Any]) -> dict[str, Any]:
        """Write config.yaml (checked first, old one kept as .bak) and use it right away."""
        try:
            new = settings_file.save(self.cfg.root, body.get("values") or {})
        except (ValueError, config.ConfigError) as exc:
            raise HttpError(HTTPStatus.BAD_REQUEST, str(exc)) from exc
        for f in fields(config.Config):
            if f.name != "root":
                setattr(self.cfg, f.name, getattr(new, f.name))
        return self.settings_page()

    def save_mail(self, body: dict[str, Any]) -> dict[str, Any]:
        try:
            mail.save_settings(
                self.cfg.root, str(body.get("address") or ""), str(body.get("app_password") or "")
            )
        except ValueError as exc:
            raise HttpError(HTTPStatus.BAD_REQUEST, str(exc)) from exc
        return mail.public(self.cfg.root)

    def check_mail(self) -> dict[str, Any]:
        if not mail.load_settings(self.cfg.root).ready:
            raise HttpError(HTTPStatus.CONFLICT, "Add your Gmail address and app password first.")

        def work(app: App, task: Task) -> dict[str, Any]:
            try:
                report = mail.check(
                    app, self.listings, connect=self.mail_connect, say=task.messages.append
                )
            except mail.MailError as exc:
                raise ValueError(str(exc)) from exc
            task.messages.append(report.text())
            task.messages += [f"Note: {e}" for e in report.errors]
            return {"today": True, "suggestions": report.suggestions}

        return self._start("Check Gmail", work)

    def accept_suggestion(self, row_id: str) -> dict[str, Any]:
        if not row_id.isdigit():
            raise HttpError(HTTPStatus.NOT_FOUND, "No such suggestion.")
        try:
            job = mail.accept(self.app, int(row_id))
        except KeyError as exc:
            raise HttpError(HTTPStatus.NOT_FOUND, str(exc.args[0])) from exc
        except (ValueError, ApplyBlocked) as exc:
            raise HttpError(HTTPStatus.CONFLICT, str(exc)) from exc
        return {"job": card(job, self.cfg), "suggestions": mail.suggestions(self.app)}

    def dismiss_suggestion(self, row_id: str) -> dict[str, Any]:
        try:
            mail.dismiss(self.cfg.root, int(row_id) if row_id.isdigit() else -1)
        except KeyError as exc:
            raise HttpError(HTTPStatus.NOT_FOUND, str(exc.args[0])) from exc
        return {"suggestions": mail.suggestions(self.app)}

    # --- background work ---------------------------------------------------------------

    def _start(self, label: str, work: Callable[[App, Task], dict[str, Any]]) -> dict[str, Any]:
        try:
            return asdict(self.tasks.start(label, work))
        except Busy as exc:
            raise HttpError(HTTPStatus.CONFLICT, str(exc)) from exc

    def tailor(self, job: Job) -> dict[str, Any]:
        assert job.id is not None
        job_id = job.id

        def work(app: App, task: Task) -> dict[str, Any]:
            current = app.require(job_id)
            if not current.keywords:
                task.messages.append("Scoring it first...")
                current = app.score_one(current)
            task.messages.append("Tailoring your resume...")
            _, report, result = app.tailor(current)
            app.export()
            task.messages.append(f"ATS match: {report.score}%")
            task.messages += [f"Check: {w}" for w in result.warnings]
            return {"job_id": job_id, "ats": report.score}

        return self._start(f"Tailor #{job_id}", work)

    def rescore(self, job: Job) -> dict[str, Any]:
        assert job.id is not None
        job_id = job.id

        def work(app: App, task: Task) -> dict[str, Any]:
            task.messages.append("Scoring against your current resume...")
            scored = app.score_one(app.require(job_id))
            app.export()
            return {"job_id": job_id, "fit": scored.fit}

        return self._start(f"Re-score #{job_id}", work)

    def add(
        self,
        body: dict[str, Any],
        *,
        label: str = "Add a job",
        then: Callable[[Job], None] | None = None,
        shortest: int = 200,
    ) -> dict[str, Any]:
        if body.get("links") is not None:
            return self.add_many(body)
        link = str(body.get("link") or "").strip()
        text = str(body.get("text") or "").strip()
        if not link and not text:
            raise HttpError(HTTPStatus.BAD_REQUEST, "Paste a job link or a job description.")
        if link and not re.match(r"^https?://", link):
            raise HttpError(HTTPStatus.BAD_REQUEST, "A link starts with https://")

        def work(app: App, task: Task) -> dict[str, Any]:
            reader = self._reader_factory(app.ask)
            posting = None
            if link:
                task.messages.append("Reading the job page...")
                try:
                    posting = reader.from_url(link)
                except PostingError as exc:
                    if not text:
                        site = urlsplit(link).netloc.removeprefix("www.") or "the site"
                        busy = "429" in str(exc)
                        raise PostingError(
                            (
                                f"{site} is limiting automatic reads right now (too many "
                                "requests). "
                                if busy
                                else f"Couldn't read that page ({exc}). "
                            )
                            + "Easiest: open the job and click the Send to Job Hunter button "
                            "there (it sends the description too). Or copy the job "
                            "description and paste it in the box with the link."
                        ) from exc
                    task.messages.append(f"Couldn't read the page ({exc}); using your text.")
            if posting is None:
                task.messages.append("Reading the description you pasted...")
                posting = from_text(app.ask, text, link or None, shortest=shortest)
            task.messages.append("Scoring it against your resume...")
            job, new = app.add(posting)
            if not new:
                task.messages.append(f"Already in your list as #{job.id}.")
            if then is not None and job.id is not None:
                then(job)
            return {"job_id": job.id, "new": new}

        return self._start(label, work)

    def add_many(self, body: dict[str, Any]) -> dict[str, Any]:
        """Many jobs at once: every job on a LinkedIn/Dice results page, or an alert email."""
        raw = body.get("links")
        if not isinstance(raw, list) or not raw:
            raise HttpError(HTTPStatus.BAD_REQUEST, "No job links to add.")
        items: list[tuple[str, str]] = []
        for entry in raw[:MAX_IMPORT]:
            url = str(entry.get("url") if isinstance(entry, dict) else entry or "").strip()
            hint = str(entry.get("hint") or "")[:300] if isinstance(entry, dict) else ""
            if re.match(r"^https?://", url):
                items.append((url, hint))
        if not items:
            raise HttpError(HTTPStatus.BAD_REQUEST, "Those don't look like job links.")
        source = str(body.get("source") or "").strip()[:120] or "sent from a page"

        def work(app: App, task: Task) -> dict[str, Any]:
            task.messages.append(
                f"{len(items)} jobs to check. Pages are read one at a time, so this takes "
                "about a minute per 25 jobs."
            )
            result = app.import_links(
                items, self._reader_factory(app.ask), label=source, pause=self.import_pause
            )
            task.messages.append(result.text())
            if result.stopped:
                task.messages.append(result.stopped)
            task.messages += [f"Couldn't read {f}" for f in result.failed[:5]]
            return {"added": result.added, "known": result.known, "dropped": result.dropped}

        return self._start(f"Add {len(items)} jobs", work)

    def run(self) -> dict[str, Any]:
        def work(app: App, task: Task) -> dict[str, Any]:
            summary: RunSummary = app.run()
            s = summary.search
            if s is not None:
                task.messages.append(
                    f"Found {s.found} postings, {summary.added} new; scored {summary.scored}; "
                    f"tailored {len(summary.tailored)}."
                )
            task.messages += [f"Note: {e}" for e in summary.errors]
            return {"added": summary.added, "scored": summary.scored}

        return self._start("Find jobs", work)

    # --- master resume -----------------------------------------------------------------

    def resume(self) -> dict[str, Any]:
        try:
            master = self.app.master
        except (FileNotFoundError, ValueError) as exc:
            raise HttpError(HTTPStatus.NOT_FOUND, str(exc)) from exc
        added = next((g["items"] for g in master["skills"] if g["category"] == App.ADDED_GROUP), [])
        return {
            "name": master["name"],
            "headline": master["headline"],
            "experience": [
                {"title": e["title"], "org": e["org"], "dates": e["dates"]}
                for e in master["experience"]
            ],
            "skills": master["skills"],
            "added_skills": added,
            "path": str(self.cfg.resume_json),
        }

    def add_skill(self, body: dict[str, Any]) -> dict[str, Any]:
        try:
            added = self.app.add_skill(str(body.get("skill", "")))
        except ValueError as exc:
            raise HttpError(HTTPStatus.BAD_REQUEST, str(exc)) from exc
        return {"added": added} | self.resume()

    def remove_skill(self, body: dict[str, Any]) -> dict[str, Any]:
        removed = self.app.remove_added_skill(str(body.get("skill", "")))
        return {"removed": removed} | self.resume()


SEARCH_SITES = ("Dice", "LinkedIn", "Indeed")
_KIND = re.compile(r"\b(contract(?:[\s-]to[\s-]hire)?|c2c|corp[\s-]to[\s-]corp|w-?2|1099|"
                   r"full[\s-]?time|part[\s-]?time)\b", re.IGNORECASE)  # fmt: skip
_PAY = re.compile(
    r"\$\s?\d[\d,.]*\s?[kK]?(?:\s*[-\u2013]\s*\$?\s?\d[\d,.]*\s?[kK]?)?"
    r"(?:\s*(?:/|per|an?)\s*(?:hr|hour|yr|year|annum))?",
    re.IGNORECASE,
)


def sent_listing(entry: Any, label: str) -> explore.Listing | None:
    """One job card from a results page, as the extension read it."""
    if not isinstance(entry, dict):
        return None
    url = board_job_link(str(entry.get("url") or ""))
    title = " ".join(str(entry.get("title") or "").split())[:200]
    if url is None or not title:
        return None

    def clip(key: str, n: int) -> str:
        return " ".join(str(entry.get(key) or "").split())[:n]

    card = clip("card", 800)
    kind = _KIND.search(f"{title} {card}")
    pay = clip("salary", 80) or (m.group(0) if (m := _PAY.search(card)) else "")
    location = clip("location", 160)
    return explore.Listing(
        url=url,
        source="sent",
        title=title,
        company=clip("company", 120),
        location=location,
        remote=True if re.search(r"\bremote\b", location, re.I) else None,
        job_type=kind.group(0) if kind else "",
        salary=pay.strip(),
        description=card,
        search=label,
    )


def _reveal_in_finder(path: str) -> None:
    if sys.platform == "darwin":
        subprocess.run(["open", "-R", path], check=False)


def page(token: str) -> bytes:
    html = resources.files("jobhunt").joinpath("static/index.html").read_text()
    return html.replace("{{TOKEN}}", token).encode()


def make_handler(board: Board, port: int) -> type[BaseHTTPRequestHandler]:
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        server_version = "JobHunter"
        sys_version = ""

        def log_message(self, fmt: str, *args: Any) -> None:  # quiet; errors still print
            pass

        def _send(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; "
                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
            )
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data: Any) -> None:
            self._send(status, json.dumps(data).encode(), "application/json")

        def _guard(self) -> bool:
            if self.headers.get("Host", "") not in allowed_hosts:
                self._json(HTTPStatus.FORBIDDEN, {"error": "Open the board at 127.0.0.1."})
                return False
            return True

        def do_GET(self) -> None:
            if not self._guard():
                return
            path = urlsplit(self.path).path
            if path == "/":
                self._send(HTTPStatus.OK, page(board.token), "text/html; charset=utf-8")
            elif path.startswith("/static/") and path[8:] in STATIC:
                body = resources.files("jobhunt").joinpath(f"static/{path[8:]}").read_bytes()
                self._send(HTTPStatus.OK, body, f"{STATIC[path[8:]]}; charset=utf-8")
            elif path.startswith("/api/"):
                self._api("GET", path, {})
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})

        def do_DELETE(self) -> None:
            self.do_POST(method="DELETE")

        def do_POST(self, method: str = "POST") -> None:
            if not self._guard():
                return
            path = urlsplit(self.path).path
            if not path.startswith("/api/"):
                self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Too much text."})
                return
            if "application/json" not in (self.headers.get("Content-Type") or ""):
                self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Send JSON."})
                return
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "Bad JSON."})
                return
            self._api(method, path, body if isinstance(body, dict) else {})

        def _api(self, method: str, path: str, body: dict[str, Any]) -> None:
            if not secrets.compare_digest(self.headers.get("X-Jobhunt-Key", ""), board.token):
                self._json(HTTPStatus.FORBIDDEN, {"error": "Reload the page."})
                return
            try:
                self._json(HTTPStatus.OK, board.handle(method, path, body))
            except HttpError as exc:
                self._json(exc.status, {"error": str(exc)})
            except Exception:
                traceback.print_exc()
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Something went wrong."})

    return Handler


def serve(port: int = 8790, open_browser: bool = True) -> None:
    cfg = config.load()
    board = Board(cfg, lambda: ClaudeCLI(model=cfg.model))
    board.origin = f"http://127.0.0.1:{port}"
    fill.write_extension(cfg.root, board.origin, board.token)  # keep its key current
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(board, port))
    url = f"http://127.0.0.1:{port}/"
    print(f"Job Hunter board: {url}  (Ctrl+C to stop)")
    if open_browser and sys.platform == "darwin":
        subprocess.run(["open", url], check=False)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
        board.close()
