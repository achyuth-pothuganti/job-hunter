"""After you apply: when to follow up, and which job sources actually get answers."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, timedelta
from typing import Any

from jobhunt.db import Job

FOLLOW_UP_DAYS = 5  # business days after applying (and after each follow-up)
MAX_FOLLOW_UPS = 2  # then the job is offered for closing instead
ANSWERED = ("replied", "interviewing", "offer", "rejected")  # any answer from them
INTERVIEWS = ("interviewing", "offer")


def add_business_days(start: date, days: int) -> date:
    d = start
    while days > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            days -= 1
    return d


def _day(value: str | None) -> date | None:
    try:
        return date.fromisoformat((value or "")[:10])
    except ValueError:
        return None


def follow_up_due(job: Job) -> date | None:
    """When to follow up on this application, or None (answered, closed, not applied)."""
    if job.status != "applied":
        return None
    due = _day(job.follow_up)
    if due is None:  # applied before follow-ups were tracked
        applied = _day(job.applied)
        due = add_business_days(applied, FOLLOW_UP_DAYS) if applied else None
    return due


def status_changes(job: Job, status: str, today: date) -> dict[str, Any]:
    """The tracking columns to set when a job moves to `status`."""
    values: dict[str, Any] = {}
    if status == "applied" and not job.applied:
        values["applied"] = today.isoformat()
        values["follow_up"] = add_business_days(today, FOLLOW_UP_DAYS).isoformat()
    if status in ANSWERED and (job.applied or job.status == "applied") and not job.replied:
        values["replied"] = today.isoformat()
    if status in INTERVIEWS and not job.interviewed:
        values["interviewed"] = today.isoformat()
    if status != "applied":
        values["follow_up"] = None
    return values


def follow_up_text(job: Job, my_name: str) -> dict[str, str]:
    """A short, plain follow-up note. Only facts from the job record; you edit and send it."""
    applied = _day(job.applied)
    when = f" on {applied:%B} {applied.day}" if applied else ""
    first = (job.recruiter_name or "").split()[0] if job.recruiter_name else ""
    company = f" at {job.company}" if job.company else ""
    body = (
        f"Hi {first or 'there'},\n\n"
        f"I applied for the {job.title} role{company}{when} and wanted to follow up. "
        "I'm still interested and can talk any time this week. "
        "Is there anything else you need from me?\n\n"
        f"Thanks,\n{my_name}".rstrip()
    )
    return {"subject": f"Following up: {job.title}", "body": body}


def source_of(job: Job) -> str:
    search = job.search or ""
    if search.startswith("Explore (") and search.endswith(")"):
        return search[9:-1]
    if job.site:
        return {"linkedin": "LinkedIn", "indeed": "Indeed", "dice": "Dice"}.get(
            job.site.lower(), job.site
        )
    return "Added by you"


def stats(jobs: Iterable[Job], today: date) -> dict[str, Any]:
    """Applications and answers, per source and for the last 7 days."""
    week_start = today - timedelta(days=6)
    rows: dict[str, dict[str, Any]] = {}
    total = {"applied": 0, "answered": 0, "interviews": 0, "this_week": 0, "waiting": 0}
    for job in jobs:
        applied = _day(job.applied)
        if applied is None:
            continue
        answered = bool(job.replied) or job.status in ANSWERED
        interview = bool(job.interviewed) or job.status in INTERVIEWS
        row = rows.setdefault(
            source_of(job), {"source": source_of(job), "applied": 0, "answered": 0, "interviews": 0}
        )
        row["applied"] += 1
        row["answered"] += answered
        row["interviews"] += interview
        total["applied"] += 1
        total["answered"] += answered
        total["interviews"] += interview
        total["this_week"] += applied >= week_start
        total["waiting"] += job.status == "applied"
    for r in [*rows.values(), total]:
        r["rate"] = round(100 * r["answered"] / r["applied"]) if r["applied"] else 0
    out = sorted(rows.values(), key=lambda r: (-r["answered"], -r["rate"], r["source"]))
    return {"total": total, "sources": out}
