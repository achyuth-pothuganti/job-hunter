"""The pipeline: find -> score -> tailor + ATS check -> (you apply) -> track."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from jobhunt import ats, resume, scoring, sheet, tracking
from jobhunt.config import Config
from jobhunt.db import Job, JobStore
from jobhunt.explore import Listing
from jobhunt.llm import Ask, LLMError
from jobhunt.posting import PostingError, Reader, canonical_url
from jobhunt.search import Scraper, SearchReport, drop_reason, find_jobs


class ApplyBlocked(Exception):
    pass


SKIP_BELOW = 50  # fit under this is marked 'skipped' (still in the spreadsheet)

Say = Callable[[str], None]


@dataclass(slots=True)
class RunSummary:
    search: SearchReport | None = None
    added: int = 0
    scored: int = 0
    tailored: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ImportSummary:
    """What happened to a batch of links (a LinkedIn results page, an alert email)."""

    total: int = 0
    added: list[int] = field(default_factory=list)
    known: int = 0
    dropped: dict[str, int] = field(default_factory=dict)
    failed: list[str] = field(default_factory=list)
    stopped: str = ""

    def text(self) -> str:
        parts = [f"{len(self.added)} new job(s) added and scored"]
        if self.dropped:
            why = ", ".join(f"{n} {reason}" for reason, n in self.dropped.items())
            parts.append(f"{sum(self.dropped.values())} skipped by your rules ({why})")
        if self.known:
            parts.append(f"{self.known} already on your board")
        if self.failed:
            parts.append(f"{len(self.failed)} couldn't be read")
        return "; ".join(parts) + "."


WORKPLACE = re.compile(r"\((remote|hybrid|on-?site)\)", re.IGNORECASE)
MAX_IMPORT = 100
FULL_TEXT = 1500  # shorter than this, a listing's text is only a teaser


class App:
    def __init__(
        self,
        cfg: Config,
        ask: Ask,
        *,
        scrape: Scraper | None = None,
        fetch: Callable[[str], str] | None = None,
        say: Say = print,
    ) -> None:
        self.cfg = cfg
        self.ask = ask
        self.scrape = scrape
        self.fetch = fetch  # web requests for Dice and career pages (None: the real web)
        self.say = say
        self.store = JobStore(cfg.db_path)
        self._master: dict[str, Any] | None = None

    def close(self) -> None:
        self.store.close()

    @property
    def master(self) -> dict[str, Any]:
        if self._master is None:
            self._master = resume.load_master(self.cfg.resume_json)
        return self._master

    # --- resume ------------------------------------------------------------------------

    def import_resume(self, source: Path) -> list[str]:
        text = resume.read_text(source)
        data, warnings = resume.structure(self.ask, text)
        path = self.cfg.resume_json
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():  # keep the previous one, in case you'd edited it by hand
            path.replace(path.with_suffix(".previous.json"))
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        self._master = data
        return warnings

    # --- pipeline ----------------------------------------------------------------------

    def find(self, summary: RunSummary) -> None:
        self.say("Searching job sites (this takes a few minutes)...")
        report = find_jobs(
            self.cfg, self.scrape, fetch=self.fetch, known=self.store.has_url, say=self.say
        )
        summary.search = report
        for job in report.kept:
            if self.store.add(job) is not None:
                summary.added += 1
        summary.errors += report.errors

    def score(self, summary: RunSummary, limit: int | None = None) -> None:
        todo = self.store.list(["new"])[:limit]
        for n, job in enumerate(todo, start=1):
            self.say(f"Scoring {n}/{len(todo)}: {job.label()}")
            try:
                self.score_one(job)
            except LLMError as exc:
                summary.errors.append(f"{job.label()}: {exc}")
                continue
            summary.scored += 1

    def score_one(self, job: Job) -> Job:
        assert job.id is not None
        s = scoring.score_job(self.ask, job, self.master, self.cfg.about_me)
        keep_status = job.status not in ("new", "scored", "skipped")
        self.store.update(
            job.id,
            fit=s.fit,
            verdict=s.verdict,
            reasons=s.reasons,
            keywords=s.keywords,
            preferred=s.preferred,
            missing=s.missing,
            watch_out=s.watch_out or None,
            recruiter_name=s.recruiter_name,
            recruiter_email=s.recruiter_email,
            recruiter_phone=s.recruiter_phone,
            status=job.status if keep_status else "skipped" if s.fit < SKIP_BELOW else "scored",
        )
        return self.require(job.id)

    def tailor(self, job: Job) -> tuple[Path, ats.ATSReport, resume.Tailored]:
        assert job.id is not None
        result = resume.tailor(
            self.ask,
            self.master,
            title=job.title,
            company=job.company or "",
            description=job.description or "",
            keywords=job.keywords,
            preferred=job.preferred,
            pages=self.cfg.resume_max_pages,
        )
        report = ats.check(
            result.resume, job.keywords, job.preferred, pages=self.cfg.resume_max_pages
        )
        name = resume.safe_filename(str(job.id), job.company or "", job.title)
        path = resume.render_docx(result.resume, self.cfg.tailored_dir / f"{name}.docx")
        path.with_suffix(".txt").write_text(resume.to_text(result.resume) + "\n")
        notes = [report.notes(), *result.warnings]
        self.store.update(
            job.id,
            resume_path=str(path),
            ats=report.score,
            ats_required=report.required_score,
            ats_notes="; ".join(n for n in notes if n) or None,
            status="ready" if job.status in ("new", "scored", "skipped", "ready") else job.status,
        )
        return path, report, result

    def tailor_best(self, summary: RunSummary) -> None:
        if self.cfg.resume_mode == "off":  # you tailor the jobs you pick
            return
        best = self.cfg.min_fit_to_tailor
        todo = [j for j in self.store.list(["scored"]) if (j.fit or 0) >= best]
        todo = todo[: self.cfg.max_tailor_per_run]
        for n, job in enumerate(todo, start=1):
            self.say(f"Tailoring resume {n}/{len(todo)}: {job.label()}")
            try:
                self.tailor(job)
            except LLMError as exc:
                summary.errors.append(f"{job.label()}: {exc}")
                continue
            assert job.id is not None
            summary.tailored.append(job.id)

    def run(self) -> RunSummary:
        summary = RunSummary()
        self.find(summary)
        self.score(summary)
        self.tailor_best(summary)
        self.export()
        return summary

    # --- one job you found yourself ------------------------------------------------------

    def add(self, job: Job) -> tuple[Job, bool]:
        """Store and score a job you found. Returns (job, is_new); a known job isn't redone."""
        known = self.store.find(job)
        if known is not None:
            return known, False
        job.search = job.search or "added by you"
        job_id = self.store.add(job)
        assert job_id is not None
        scored = self.score_one(self.require(job_id))
        self.export()
        return scored, True

    def import_links(
        self,
        items: list[tuple[str, str]],
        reader: Reader,
        *,
        label: str = "sent from a page",
        pause: float = 2.0,
    ) -> ImportSummary:
        """Add many jobs at once: [(link, hint)], where the hint is the job card's text
        from the page it came from ('United States (Remote)'). Unlike adding one job,
        your rules (remote, contract, titles) apply first: skipped jobs cost nothing.
        Pages are read one at a time with a pause, and the import stops politely if the
        site asks it to slow down."""
        out = ImportSummary()
        hints: dict[str, str] = {}
        for url, hint in items:
            hints.setdefault(canonical_url(url), hint)
        todo = list(hints.items())[:MAX_IMPORT]
        out.total = len(todo)
        first = True
        for n, (url, hint) in enumerate(todo, start=1):
            if self.store.has_url(url):
                out.known += 1
                continue
            if not first:  # LinkedIn is quick to say "too many requests"
                time.sleep(pause if "linkedin.com" in url else min(pause, 0.5))
            first = False
            self.say(f"Reading {n}/{out.total}: {url}")
            try:
                job = reader.from_url(url)
            except PostingError as exc:
                if "429" in str(exc) or "blocked" in str(exc):
                    out.stopped = (
                        f"The site asked us to slow down ({exc}). Stopped after {n - 1} of "
                        f"{out.total}; send the page again in a few minutes to get the rest."
                    )
                    break
                out.failed.append(f"{url}: {exc}")
                continue
            m = WORKPLACE.search(hint or "")
            if m:  # the card says it plainly: trust it over the job page
                where = m.group(1).lower().replace("-", "")
                job.remote = where == "remote"
                if where != "remote":
                    job.location = f"{job.location or ''} ({m.group(1)})".strip()
            reason = drop_reason(job, None, self.cfg)
            if reason:
                out.dropped[reason] = out.dropped.get(reason, 0) + 1
                continue
            job.search = label
            try:
                added, new = self.add(job)
            except LLMError as exc:
                out.failed.append(f"{url}: scoring failed ({exc})")
                continue
            if new and added.id is not None:
                out.added.append(added.id)
            else:
                out.known += 1
        return out

    def add_listings(
        self, listings: list[Listing], reader: Reader, *, pause: float = 0.5
    ) -> ImportSummary:
        """Jobs you picked on the Explore page. You chose them, so your remote/contract
        rules don't drop them. A listing with only a teaser (Dice cards, Adzuna) is read in
        full from its page first, so scoring sees the whole description."""
        out = ImportSummary(total=len(listings))
        for n, item in enumerate(listings, start=1):
            if self.store.has_url(item.url):
                out.known += 1
                continue
            job = item.as_job()
            if len(item.description) < FULL_TEXT:
                if n > 1:
                    time.sleep(pause)
                self.say(f"Reading {n}/{out.total}: {item.title}")
                try:
                    page = reader.from_url(item.url)
                except PostingError as exc:
                    if "429" in str(exc):
                        out.stopped = (
                            f"The site asked us to slow down. Stopped after {n - 1} of "
                            f"{out.total}; add the rest again in a few minutes."
                        )
                        break
                    if len(item.description) < 200:
                        out.failed.append(f"{item.title}: {exc}")
                        continue
                    self.say(f"Couldn't read the full page ({exc}); using the summary.")
                else:
                    job.description = page.description or job.description
                    job.company = job.company or page.company
                    job.location = job.location or page.location
                    job.salary = job.salary or page.salary
                    job.job_type = job.job_type or page.job_type
                    job.date_posted = job.date_posted or page.date_posted
                    job.url_direct = page.url_direct
                    if job.remote is None:
                        job.remote = page.remote
            self.say(f"Scoring {n}/{out.total}: {item.title}")
            try:
                added, new = self.add(job)
            except LLMError as exc:
                out.failed.append(f"{item.title}: scoring failed ({exc})")
                continue
            if new and added.id is not None:
                out.added.append(added.id)
            else:
                out.known += 1
        return out

    # --- tracking ----------------------------------------------------------------------

    def mark(self, job_id: int, status: str, note: str | None = None) -> Job:
        job = self.require(job_id)
        if status == "applied" and job.status != "applied":
            self.check_can_apply(job)
        values: dict[str, Any] = {"status": status}
        values |= tracking.status_changes(job, status, date.today())
        if note:
            values["notes"] = f"{job.notes}\n{note}" if job.notes else note
        self.store.update(job_id, **values)
        self.export()
        return self.require(job_id)

    def followed_up(self, job_id: int, *, snooze_days: int = 0) -> Job:
        """You followed up (or want to wait a few more days): set the next date."""
        job = self.require(job_id)
        if job.status != "applied":
            raise ValueError(f"#{job_id} isn't waiting for an answer.")
        today = date.today()
        if snooze_days:
            nxt = tracking.add_business_days(today, snooze_days)
            self.store.update(job_id, follow_up=nxt.isoformat())
            return self.require(job_id)
        count = job.follow_ups + 1
        nxt = tracking.add_business_days(today, tracking.FOLLOW_UP_DAYS)
        note = f"{today:%b} {today.day}: followed up ({count})"
        notes = f"{job.notes}\n{note}" if job.notes else note
        self.store.update(job_id, follow_ups=count, follow_up=nxt.isoformat(), notes=notes)
        self.export()
        return self.require(job_id)

    def apply_score(self, job: Job) -> int | None:
        """The ATS match your apply rule checks (apply_on: all or required)."""
        return job.ats_required if self.cfg.apply_on == "required" else job.ats

    def check_can_apply(self, job: Job) -> None:
        """Your rule: no application below min_ats_to_apply (and none without a resume)."""
        need = self.cfg.min_ats_to_apply
        if need and not job.resume_path:
            raise ApplyBlocked(f"No tailored resume for #{job.id} yet: tailor it first.")
        score = self.apply_score(job)
        if need and score is None:
            raise ApplyBlocked(f"Re-tailor #{job.id} to measure its required-keyword match.")
        if (score or 0) < need:
            which = "required keywords" if self.cfg.apply_on == "required" else "keywords"
            raise ApplyBlocked(
                f"#{job.id} matches {score or 0}% of the job's {which}; your minimum is "
                f"{need}%. Add the missing skills you really have, then re-tailor."
            )

    # --- your master resume ------------------------------------------------------------

    ADDED_GROUP = "Additional skills"

    def add_skill(self, skill: str) -> bool:
        """Add a skill you confirmed you have. False if the resume already mentions it."""
        skill = " ".join(skill.split())
        if not skill or len(skill) > 60:
            raise ValueError("A skill is a short name, like 'Spring Boot'.")
        master = self.master
        if resume.contains_term(resume.to_text(master), skill):
            return False
        group = next((g for g in master["skills"] if g["category"] == self.ADDED_GROUP), None)
        if group is None:
            group = {"category": self.ADDED_GROUP, "items": []}
            master["skills"].append(group)
        group["items"].append(skill)
        self._save_master(master)
        return True

    def remove_added_skill(self, skill: str) -> bool:
        master = self.master
        for group in master["skills"]:
            if group["category"] == self.ADDED_GROUP and skill in group["items"]:
                group["items"].remove(skill)
                if not group["items"]:
                    master["skills"].remove(group)
                self._save_master(master)
                return True
        return False

    def _save_master(self, master: dict[str, Any]) -> None:
        path = self.cfg.resume_json
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(master, indent=2, ensure_ascii=False) + "\n")
        tmp.replace(path)
        self._master = master

    def require(self, job_id: int) -> Job:
        job = self.store.get(job_id)
        if job is None:
            raise KeyError(f"No job #{job_id}")
        return job

    def export(self) -> Path:
        return sheet.export(self.store.list(), self.cfg.sheet_path)
