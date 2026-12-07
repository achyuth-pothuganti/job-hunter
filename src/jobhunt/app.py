"""The pipeline: find -> score -> tailor + ATS check -> (you apply) -> track."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from jobhunt import ats, resume, scoring, sheet
from jobhunt.config import Config
from jobhunt.db import Job, JobStore
from jobhunt.llm import Ask, LLMError
from jobhunt.search import Scraper, SearchReport, find_jobs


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
        )
        report = ats.check(result.resume, job.keywords, job.preferred)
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

    # --- tracking ----------------------------------------------------------------------

    def mark(self, job_id: int, status: str, note: str | None = None) -> Job:
        job = self.require(job_id)
        if status == "applied" and job.status != "applied":
            self.check_can_apply(job)
        values: dict[str, Any] = {"status": status}
        if status == "applied" and not job.applied:
            values["applied"] = date.today().isoformat()
        if note:
            values["notes"] = f"{job.notes}\n{note}" if job.notes else note
        self.store.update(job_id, **values)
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
