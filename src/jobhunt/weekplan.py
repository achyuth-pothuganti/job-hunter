"""The week's plan: when you'll search and how much, written on Monday, then plan against
actual.

Why: in a randomized trial with 1,097 young job seekers, writing a concrete plan (which days
and hours to search, how many applications to send) raised applications by about 15% and
led to about 30% more job offers at follow-up; reminders alone weren't what helped (Abel,
Burger, Carranza and Piraino, AEJ: Applied Economics, 2019;
https://www.aeaweb.org/articles?id=10.1257/app.20170566). It was run in South Africa, so how
far it carries over is untested.

The actuals come from your board (the day you marked a job applied or interviewing) and the
log of messages you sent (contacts.py). Plans stay on this Mac in ~/JobHunt/plan.json
(readable only by you).
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from jobhunt.db import Job

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
HISTORY = 6  # weeks shown as plan against actual
EVIDENCE = "https://www.aeaweb.org/articles?id=10.1257/app.20170566"
MOST_APPLICATIONS = 100
MOST_MESSAGES = 50


def path(root: Path) -> Path:
    return root / "plan.json"


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def load(root: Path) -> dict[str, Any]:
    try:
        data = json.loads(path(root).read_text())
    except (OSError, ValueError):
        data = {}
    weeks = data.get("weeks") if isinstance(data, dict) else None
    return {"weeks": {k: v for k, v in (weeks or {}).items() if isinstance(v, dict)}}


def _save(root: Path, data: dict[str, Any]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    tmp = path(root).with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    tmp.replace(path(root))


def _count(value: Any, most: int, what: str) -> int:
    try:
        n = int(value or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{what}: give a number.") from exc
    if not 0 <= n <= most:
        raise ValueError(f"{what}: between 0 and {most}.")
    return n


def _text(value: Any, most: int) -> str:
    return " ".join(str(value or "").split())[:most]


def save_week(root: Path, body: dict[str, Any], today: date | None = None) -> dict[str, Any]:
    """This week's plan: applications and messages to send, the days and time you'll
    search, and the first thing you'll do."""
    days = [d for d in DAYS if d in {str(x).lower()[:3] for x in body.get("days") or []}]
    apps = _count(body.get("applications"), MOST_APPLICATIONS, "Applications")
    msgs = _count(body.get("messages"), MOST_MESSAGES, "Messages")
    if not days:
        raise ValueError("Pick the days you'll search: a plan says when.")
    if not apps and not msgs:
        raise ValueError("Plan at least one application or message.")
    week = monday(today or date.today()).isoformat()
    data = load(root)
    data["weeks"][week] = {
        "applications": apps,
        "messages": msgs,
        "days": days,
        "time": _text(body.get("time"), 40),
        "first": _text(body.get("first"), 200),
        "made": (today or date.today()).isoformat(),
    }
    _save(root, data)
    return data


def skip_week(root: Path, today: date | None = None) -> dict[str, Any]:
    """No plan this week: stop asking until next Monday."""
    week = monday(today or date.today()).isoformat()
    data = load(root)
    data["weeks"][week] = {"skipped": True}
    _save(root, data)
    return data


def _day(value: str | None) -> date | None:
    try:
        return date.fromisoformat((value or "")[:10])
    except ValueError:
        return None


def actual(jobs: Iterable[Job], sent: Iterable[str], week: date) -> dict[str, int]:
    """What happened in the week starting `week`: applications (the day you marked each
    applied), interviews and messages sent."""
    end = week + timedelta(days=6)

    def inside(value: str | None) -> bool:
        d = _day(value)
        return d is not None and week <= d <= end

    jobs = list(jobs)
    return {
        "applications": sum(1 for j in jobs if inside(j.applied)),
        "interviews": sum(1 for j in jobs if inside(j.interviewed)),
        "messages": sum(1 for s in sent if inside(s)),
    }


def card(
    data: dict[str, Any], jobs: Iterable[Job], sent: Iterable[str], today: date | None = None
) -> dict[str, Any]:
    """Today's card: this week's plan (or the ask for one), how far along you are, and the
    last few weeks' plans against what happened."""
    today = today or date.today()
    this = monday(today)
    jobs, sent = list(jobs), list(sent)
    plan = data["weeks"].get(this.isoformat())
    out: dict[str, Any] = {
        "week": this.isoformat(),
        "today": DAYS[today.weekday()],
        "evidence": EVIDENCE,
        "ask": plan is None,
        "skipped": bool(plan and plan.get("skipped")),
        "plan": plan if plan and not plan.get("skipped") else None,
        "actual": actual(jobs, sent, this),
    }
    if out["plan"]:
        days = out["plan"]["days"]
        done = [d for d in days if DAYS.index(d) <= today.weekday()]
        # Where you'd be if you spread the plan evenly over your days.
        share = len(done) / len(days) if days else 1
        out["pace"] = {
            k: round(out["plan"][k] * share) for k in ("applications", "messages")
        }  # fmt: skip
        out["search_today"] = out["today"] in days
        out["days_left"] = sum(1 for d in days if DAYS.index(d) >= today.weekday())
    past = []
    for n in range(1, HISTORY + 1):
        week = this - timedelta(weeks=n)
        p = data["weeks"].get(week.isoformat())
        if p and not p.get("skipped"):
            past.append({"week": week.isoformat(), "plan": p, "actual": actual(jobs, sent, week)})
    out["past"] = past
    # Your last plan, to start from (the form is filled with it).
    last = next((p["plan"] for p in past), None)
    out["last_plan"] = last
    return out
