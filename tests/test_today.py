"""Today list, follow-up tracking and the morning run."""

from __future__ import annotations

import plistlib
import subprocess
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from test_explore import Web
from test_web import board  # noqa: F401  (fixture)

from jobhunt import daily, tracking
from jobhunt.db import Job


def test_business_days_and_note() -> None:
    fri = date(2026, 12, 4)
    assert tracking.add_business_days(fri, 1) == date(2026, 12, 7)  # Monday
    assert tracking.add_business_days(fri, 5) == date(2026, 12, 11)
    job = Job(url="u", title="Python Developer", company="Acme", applied="2026-12-01",
              recruiter_name="Dana Lee")  # fmt: skip
    note = tracking.follow_up_text(job, "Sam Rivera")
    assert note["subject"] == "Following up: Python Developer"
    assert note["body"].startswith("Hi Dana,") and "Acme on December 1" in note["body"]
    assert note["body"].endswith("Sam Rivera")


def test_stats_per_source() -> None:
    today = date(2026, 12, 10)
    jobs = [
        Job(url="1", title="a", site="linkedin", applied="2026-12-09", status="applied"),
        Job(url="2", title="b", site="linkedin", applied="2026-11-01", status="rejected",
            replied="2026-11-05"),
        Job(url="3", title="c", search="Explore (Dice)", applied="2026-12-08",
            status="interviewing", replied="2026-12-09", interviewed="2026-12-09"),
        Job(url="4", title="d", status="ready"),
    ]  # fmt: skip
    s = tracking.stats(jobs, today)
    assert s["total"] == {"applied": 3, "answered": 2, "interviews": 1, "this_week": 2,
                          "waiting": 1, "rate": 67}  # fmt: skip
    assert [r["source"] for r in s["sources"]] == ["Dice", "LinkedIn"]
    assert s["sources"][1]["rate"] == 50


def _ready(b: Any) -> int:
    b.app.run()  # one job, tailored, ATS 70
    job = b.app.store.list()[0]
    b.app.store.update(job.id, ats=98, ats_required=98)
    return job.id


def test_tracking_after_you_apply(board: Any) -> None:  # noqa: F811
    b, c, _ = board
    job_id = _ready(b)
    d = c.post(f"/api/jobs/{job_id}/status", {"status": "applied"})
    today = date.today()
    assert d["applied"] == today.isoformat()
    assert d["follow_up"] == tracking.add_business_days(today, 5).isoformat()
    d = c.post(f"/api/jobs/{job_id}/followup", {"action": "done"})
    assert d["follow_ups"] == 1 and "followed up (1)" in d["notes"]
    c.post(f"/api/jobs/{job_id}/followup", {"action": "later"}, 400)
    d = c.post(f"/api/jobs/{job_id}/status", {"status": "replied"})
    assert d["replied"] == today.isoformat() and d["follow_up"] is None
    c.post(f"/api/jobs/{job_id}/followup", {"action": "done"}, 409)  # not waiting any more
    c.post(f"/api/jobs/{job_id}/status", {"status": "interviewing"})
    assert b.app.store.get(job_id).interviewed == today.isoformat()
    stats = c.get("/api/today")["stats"]["total"]
    assert (stats["applied"], stats["answered"], stats["interviews"]) == (1, 1, 1)


def test_today_list(board: Any) -> None:  # noqa: F811
    b, c, _ = board
    b._fetch = Web()
    b.app.run()
    [job] = b.app.store.list()
    t = c.get("/api/today")
    assert t["ready"] == [] and t["almost"] == []  # 70 is far from 97
    b.app.store.update(job.id, ats=90, ats_required=90)
    [almost] = c.get("/api/today")["almost"]
    assert almost["id"] == job.id and almost["score"] == 90
    assert set(almost) >= {"retailor", "missing"}
    b.app.store.update(job.id, ats=98, ats_required=98)
    [ready] = c.get("/api/today")["ready"]
    assert ready["id"] == job.id
    c.post(f"/api/jobs/{job.id}/status", {"status": "applied"})
    assert c.get("/api/today")["follow_up"] == []  # not due yet
    week_ago = (date.today() - timedelta(days=8)).isoformat()
    b.app.store.update(job.id, applied=week_ago, follow_up=week_ago, recruiter_email="r@x.io")
    t = c.get("/api/today")
    [due] = t["follow_up"]
    assert due["days_waiting"] == 8 and due["recruiter_email"] == "r@x.io"
    assert due["draft"]["body"].startswith("Hi Jane,") and not due["give_up"]  # from the posting
    assert t["ready"] == [] and t["counts"]["follow_up"] == 1
    # New Explore listings show up too.
    b.listings.save([_listing()], today=date.today().isoformat())
    assert c.get("/api/today")["explore"]["new"] == 1


def _listing() -> Any:
    from jobhunt import explore

    return explore._finish(
        explore.Listing(url="https://x.io/9", source="dice", title="Python Developer",
                        location="Remote", job_type="Contract")
    )  # fmt: skip


def test_morning_run_and_schedule(board: Any, tmp_path: Path) -> None:  # noqa: F811
    b, c, _ = board
    b._fetch = Web()
    calls: list[list[str]] = []

    def launchctl(args: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    b.launch_agents, b.launchctl = tmp_path / "agents", launchctl
    assert c.get("/api/today")["schedule"]["on"] is False
    st = c.post("/api/daily/schedule", {"on": True, "time": "07:45"})
    assert st == {"on": True, "time": "07:45", "days": "Mon\u2013Fri"}
    plist = plistlib.loads(daily.plist_path(b.launch_agents).read_bytes())
    assert plist["ProgramArguments"][-2:] == ["daily", "--notify"]
    assert [d["Weekday"] for d in plist["StartCalendarInterval"]] == [1, 2, 3, 4, 5]
    assert plist["EnvironmentVariables"]["JOBHUNT_HOME"] == str(b.cfg.root)
    assert calls[-1][0] == "bootstrap"
    c.post("/api/daily/schedule", {"on": True, "time": "7.30pm"}, 400)
    assert c.post("/api/daily/schedule", {"on": False})["on"] is False
    assert not daily.plist_path(b.launch_agents).exists()

    c.post("/api/daily/run")
    b.tasks.wait()
    assert b.tasks.current.state == "done", b.tasks.current.messages
    morning = c.get("/api/today")["morning"]
    assert morning["ok"] and morning["new_jobs"] == 1 and morning["new_listings"] >= 1
    assert morning["headline"] in b.tasks.current.messages


def test_one_morning_run_at_a_time(board: Any) -> None:  # noqa: F811
    b, _, _ = board
    import fcntl

    with open(b.cfg.root / ".daily.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        report = daily.run(b.app, b.listings, fetch=Web(), say=lambda _m: None)
    assert not report.ok and "already" in report.lines[0]
