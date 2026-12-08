"""The OPT clock: unemployment days used against the limit, and what to report by when.

The rules it counts by (check your own case with your school's DSO):
- Post-completion OPT allows 90 days of unemployment in total; the STEM OPT extension adds 60,
  for 150 in total across both. Days count from your EAD's start date; a day you aren't
  working (at least 20 hours a week, related to your degree) counts.
  https://studyinthestates.dhs.gov/sevis-help-hub/student-records/fm-student-employment/f-1-optional-practical-training-opt
  https://www.uscis.gov/working-in-the-united-states/students-and-exchange-visitors/optional-practical-training-extension-for-stem-students-stem-opt
- Report a new job, or the end of one, within 10 days.
- STEM OPT needs an employer enrolled in E-Verify (and a Form I-983). E-Verify has a public
  employer search but no list to download, so Job Hunter never looks employers up itself: it
  opens the search for you and keeps what you found.

Everything stays on this Mac in ~/JobHunt/opt.json (readable only by you).
"""

from __future__ import annotations

import json
import os
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from jobhunt import discover

LIMIT = 90
STEM_LIMIT = 150
REPORT_DAYS = 10
WARN_LEFT = 30
SOURCES = {
    "opt": "https://studyinthestates.dhs.gov/sevis-help-hub/student-records/fm-student-employment/f-1-optional-practical-training-opt",
    "stem": "https://www.uscis.gov/working-in-the-united-states/students-and-exchange-visitors/optional-practical-training-extension-for-stem-students-stem-opt",
    "everify": "https://www.e-verify.gov/about-e-verify/e-verify-data/how-to-find-participating-employers",
}  # fmt: skip
EVERIFY_ANSWERS = ("enrolled", "not found")


def path(root: Path) -> Path:
    return root / "opt.json"


def load(root: Path) -> dict[str, Any]:
    try:
        data = json.loads(path(root).read_text())
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {
        "start": str(data.get("start") or ""),
        "end": str(data.get("end") or ""),
        "stem": bool(data.get("stem")),
        "jobs": [j for j in data.get("jobs") or [] if isinstance(j, dict)],
        "everify": data.get("everify") if isinstance(data.get("everify"), dict) else {},
    }


def _save(root: Path, data: dict[str, Any]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    tmp = path(root).with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    tmp.replace(path(root))


def _day(value: Any, what: str) -> str:
    text = str(value or "").strip()[:10]
    if not text:
        return ""
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError as exc:
        raise ValueError(f"{what}: give a date like 2026-06-01.") from exc


def update(root: Path, body: dict[str, Any]) -> dict[str, Any]:
    """Your OPT dates and STEM status (empty start: the clock is off)."""
    data = load(root)
    start, end = _day(body.get("start"), "OPT start"), _day(body.get("end"), "OPT end")
    if start and end and end < start:
        raise ValueError("The OPT end date is before its start.")
    data |= {"start": start, "end": end, "stem": bool(body.get("stem"))}
    _save(root, data)
    return data


def add_job(root: Path, employer: str, start: str, end: str = "") -> dict[str, Any]:
    employer = " ".join(str(employer or "").split())[:120]
    if not employer:
        raise ValueError("Which employer?")
    s, e = _day(start, "Start"), _day(end, "End")
    if not s:
        raise ValueError("When did (or will) it start?")
    if e and e < s:
        raise ValueError("It ends before it starts.")
    data = load(root)
    data["jobs"].append({"employer": employer, "start": s, "end": e,
                         "reported_start": False, "reported_end": False})  # fmt: skip
    _save(root, data)
    return data


def change_job(root: Path, index: int, body: dict[str, Any]) -> dict[str, Any]:
    """End a job, mark a start or an end as reported, or remove it."""
    data = load(root)
    if not 0 <= index < len(data["jobs"]):
        raise KeyError(index)
    job = data["jobs"][index]
    if body.get("remove"):
        data["jobs"].pop(index)
    else:
        if "end" in body:
            e = _day(body.get("end"), "End")
            if e and e < job["start"]:
                raise ValueError("It ends before it starts.")
            if e != job.get("end"):
                job["reported_end"] = False
            job["end"] = e
        for k in ("reported_start", "reported_end"):
            if k in body:
                job[k] = bool(body[k])
    _save(root, data)
    return data


def everify_key(company: str) -> str:
    return discover.name_key(company)


def set_everify(root: Path, company: str, answer: str, today: date | None = None) -> None:
    """What you found in E-Verify's employer search for this company ("" forgets it)."""
    if answer and answer not in EVERIFY_ANSWERS:
        raise ValueError(f"Answer one of: {', '.join(EVERIFY_ANSWERS)}.")
    key = everify_key(company)
    if not key:
        raise ValueError("Which company?")
    data = load(root)
    if answer:
        day = (today or date.today()).isoformat()
        data["everify"][key] = {"company": company[:120], "answer": answer, "day": day}
    else:
        data["everify"].pop(key, None)
    _save(root, data)


def everify_for(data: dict[str, Any], company: str) -> dict[str, Any] | None:
    return data["everify"].get(everify_key(company)) if company else None


def clock(data: dict[str, Any], today: date | None = None) -> dict[str, Any]:
    """Days used, days left, when they'd run out, and reports due."""
    today = today or date.today()
    if not data.get("start"):
        return {"on": False}
    start = date.fromisoformat(data["start"])
    end = date.fromisoformat(data["end"]) if data.get("end") else None
    limit = STEM_LIMIT if data.get("stem") else LIMIT
    out: dict[str, Any] = {"on": True, "start": data["start"], "end": data.get("end", ""),
                           "stem": bool(data.get("stem")), "limit": limit,
                           "sources": SOURCES}  # fmt: skip
    last = min(today, end) if end else today
    working: set[date] = set()
    for j in data["jobs"]:
        s = date.fromisoformat(j["start"])
        e = date.fromisoformat(j["end"]) if j.get("end") else last
        d = max(s, start)
        while d <= min(e, last):
            working.add(d)
            d += timedelta(days=1)
    span = (last - start).days + 1 if last >= start else 0
    used = sum(1 for n in range(span) if start + timedelta(days=n) not in working)
    left = max(0, limit - used)
    started = today >= start
    over = end is not None and today > end
    idle = started and not over and today not in working
    out |= {
        "started": started,
        "over": over,
        "used": used,
        "left": left,
        "working_now": started and not over and today in working,
        # If you stay without work: the day the limit is reached.
        "runs_out": (today + timedelta(days=left)).isoformat() if idle and left else "",
        "level": "bad" if left <= 10 else "warn" if left <= WARN_LEFT else "ok",
    }
    reports = []
    for i, j in enumerate(data["jobs"]):
        for what, day_key, done_key in (("started", "start", "reported_start"),
                                        ("ended", "end", "reported_end")):  # fmt: skip
            day = j.get(day_key)
            if not day or j.get(done_key) or date.fromisoformat(day) > today:
                continue
            by = date.fromisoformat(day) + timedelta(days=REPORT_DAYS)
            reports.append({
                "job": i, "employer": j["employer"], "what": what, "day": day,
                "by": by.isoformat(), "late": today > by, "mark": done_key,
            })  # fmt: skip
    out["reports"] = reports
    out["jobs"] = data["jobs"]
    return out
