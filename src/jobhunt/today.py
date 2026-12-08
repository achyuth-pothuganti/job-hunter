"""The Today list: what to do now, in order.

1. Follow-ups that are due (applications with no answer yet).
2. Jobs that meet your ATS rule: apply.
3. Jobs a few points short: what's missing, and whether a re-tailor fixes it.
4. Good fits not tailored yet.
5. New listings in Explore.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

from jobhunt import daily, explore, mail, resume, signals, tracking
from jobhunt.app import App, ApplyBlocked
from jobhunt.db import Job

ALMOST = 10  # "one step away": within this many points of your ATS minimum
LIMIT = 12  # items per section


def _posted_days(job: Job, today: date) -> int | None:
    for value in (job.date_posted, job.found):
        try:
            return max(0, (today - date.fromisoformat((value or "")[:10])).days)
        except ValueError:
            continue
    return None


def _flags(job: Job, listings: explore.ListingStore | None, today: date) -> list[str]:
    """Reposted, Old, Possibly evergreen, and what the posting says about visas (No
    sponsorship, US citizens only, Clearance): shown wherever Today lists the job."""
    reposted = bool(listings and job.company and listings.history_flag(job.company, job.title))
    ghost = signals.ghost_flags(
        title=job.title, posted=job.date_posted, found=job.found, reposted=reposted, today=today
    )
    tags, _ = signals.visa(job.title, job.description or "")
    return ghost + [signals.VISA_LABELS[t] for t in tags if t in signals.VISA_BLOCKS]


def _item(
    job: Job, app: App, today: date, listings: explore.ListingStore | None = None
) -> dict[str, Any]:
    return {
        "id": job.id,
        "title": job.title,
        "company": job.company,
        "fit": job.fit,
        "score": app.apply_score(job),
        "salary": job.salary,
        "source": tracking.source_of(job),
        "posted_days": _posted_days(job, today),
        "url": job.apply_url,
        "flags": _flags(job, listings, today),
    }


def _tailored(job: Job) -> str | None:
    if not job.resume_path:
        return None
    path = Path(job.resume_path).with_suffix(".txt")
    return path.read_text() if path.exists() else None


def _gaps(job: Job, master_text: str, terms: list[str]) -> dict[str, list[str]]:
    """Required keywords the tailored resume lacks: on your master (re-tailor) or not."""
    tailored = _tailored(job) or ""
    out: dict[str, list[str]] = {"retailor": [], "missing": []}
    for term in terms:
        if resume.contains_term(tailored, term):
            continue
        key = "retailor" if resume.contains_term(master_text, term) else "missing"
        out[key].append(term)
    return out


def build(
    app: App,
    listings: explore.ListingStore,
    today: date | None = None,
    schedule: dict[str, Any] | None = None,
) -> dict[str, Any]:
    today = today or date.today()
    cfg = app.cfg
    jobs = app.store.list()
    need = cfg.min_ats_to_apply
    try:
        master = app.master
        master_text = resume.to_text(master)
        my_name = str(master.get("name") or "").title()
    except (FileNotFoundError, ValueError):
        master_text, my_name = "", ""

    follow, ready, almost, tailor = [], [], [], []
    for job in jobs:
        due = tracking.follow_up_due(job)
        if due is not None and due <= today:
            applied = date.fromisoformat(job.applied[:10]) if job.applied else today
            follow.append(
                _item(job, app, today, listings)
                | {
                    "applied": job.applied,
                    "days_waiting": (today - applied).days,
                    "follow_ups": job.follow_ups,
                    "give_up": job.follow_ups >= tracking.MAX_FOLLOW_UPS,
                    "recruiter_email": job.recruiter_email,
                    "recruiter_name": job.recruiter_name,
                    "draft": tracking.follow_up_text(job, my_name),
                }
            )
            continue
        if job.status not in ("ready", "scored", "new"):
            continue
        score = app.apply_score(job)
        if job.resume_path and score is not None:
            try:
                app.check_can_apply(job)
                ready.append(_item(job, app, today, listings))
                continue
            except ApplyBlocked:
                pass
            if score >= need - ALMOST:
                terms = job.keywords if cfg.apply_on == "required" else job.keywords + job.preferred
                almost.append(_item(job, app, today, listings) | _gaps(job, master_text, terms))
                continue
        good_fit = (job.fit or 0) >= cfg.min_fit_to_tailor
        if not job.resume_path and job.status == "scored" and good_fit:
            tailor.append(_item(job, app, today, listings))

    def fresh_first(item: dict[str, Any]) -> tuple[int, int]:
        age = item["posted_days"]
        return (age if age is not None else 99, -(item["fit"] or 0))

    follow.sort(key=lambda i: -i["days_waiting"])
    ready.sort(key=fresh_first)
    almost.sort(key=lambda i: (-(i["score"] or 0), -(i["fit"] or 0)))
    tailor.sort(key=lambda i: -(i["fit"] or 0))

    return {
        "today": today.isoformat(),
        "min_ats": need,
        "follow_up": follow[:LIMIT],
        "ready": ready[:LIMIT],
        "almost": almost[:LIMIT],
        "tailor": tailor[:LIMIT],
        "counts": {
            "follow_up": len(follow),
            "ready": len(ready),
            "almost": len(almost),
            "tailor": len(tailor),
        },
        "suggestions": mail.suggestions(app),
        "explore": _explore(listings, {j.url for j in jobs}, today, app.cfg),
        "stats": tracking.stats(jobs, today),
        "morning": daily.last_report(cfg.root),
        "schedule": schedule or daily.schedule_status(),
    }


def _explore(
    listings: explore.ListingStore, on_board: set[str], today: date, cfg: Any
) -> dict[str, Any]:
    """New listings that fit your settings (remote_only, job_type, excluded titles)."""
    since = (today - timedelta(days=1)).isoformat()
    rows = [r for r in listings.rows() if explore.wanted(r, cfg) and r["url"] not in on_board]
    new = [r for r in rows if (r.get("found") or "") >= since]
    new.sort(key=lambda r: r.get("posted") or "", reverse=True)
    keep = ("id", "title", "company", "salary", "posted", "source", "url")
    return {
        "new": len(new),
        "matching": len(rows),
        "top": [{k: r.get(k) for k in keep} for r in new[:6]],
        "last": listings.last_refresh(),
    }
