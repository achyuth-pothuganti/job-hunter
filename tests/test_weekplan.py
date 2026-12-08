"""The week's plan: saving it, plan against actual from the board and the outreach log, and
the Today card."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest
from test_web import board  # noqa: F401  (fixture)

from jobhunt import weekplan
from jobhunt.db import Job

WED = date(2026, 12, 9)  # the week of Monday 7 December 2026
PLAN = {"applications": 10, "messages": "4", "days": ["Mon", "wed", "fri", "xyz"],
        "time": " 9\u201311  am ", "first": "Apply to the three in Apply now"}  # fmt: skip


def job(n: int, applied: str | None = None, interviewed: str | None = None) -> Job:
    return Job(url=f"https://x.io/{n}", title="Engineer", applied=applied,
               interviewed=interviewed)  # fmt: skip


def test_save_and_check(home: Path) -> None:
    assert weekplan.monday(WED) == date(2026, 12, 7)
    data = weekplan.save_week(home, PLAN, WED)
    assert (home / "plan.json").stat().st_mode & 0o777 == 0o600
    week = data["weeks"]["2026-12-07"]
    assert week["days"] == ["mon", "wed", "fri"] and week["messages"] == 4
    assert week["time"] == "9\u201311 am" and week["made"] == "2026-12-09"
    for bad, match in (
        ({**PLAN, "days": []}, "days"),
        ({**PLAN, "applications": 0, "messages": 0}, "at least one"),
        ({**PLAN, "applications": "lots"}, "a number"),
        ({**PLAN, "applications": 500}, "between"),
    ):
        with pytest.raises(ValueError, match=match):
            weekplan.save_week(home, bad, WED)


def test_card_plan_against_actual(home: Path) -> None:
    jobs = [
        job(1, "2026-12-07T10:00:00"), job(2, "2026-12-09"), job(3, "2026-12-14"),
        job(4, "2026-12-01", interviewed="2026-12-08"), job(5), job(6, "2026-12-02"),
    ]  # fmt: skip
    sent = ["2026-12-08", "2026-12-03", "2026-12-04"]
    c = weekplan.card(weekplan.load(home), jobs, sent, WED)
    assert c["ask"] and c["plan"] is None and c["past"] == [] and c["last_plan"] is None
    assert c["actual"] == {"applications": 2, "interviews": 1, "messages": 1}

    weekplan.save_week(home, {**PLAN, "applications": 5, "messages": 2}, date(2026, 11, 30))
    weekplan.save_week(home, PLAN, WED)
    c = weekplan.card(weekplan.load(home), jobs, sent, WED)
    assert not c["ask"] and c["plan"]["applications"] == 10
    # Mon and Wed of Mon/Wed/Fri: two thirds of the way.
    assert c["pace"] == {"applications": 7, "messages": 3}
    assert c["search_today"] and c["days_left"] == 2 and c["today"] == "wed"
    [last] = c["past"]
    assert last["week"] == "2026-11-30"
    assert last["actual"] == {"applications": 2, "interviews": 0, "messages": 2}
    assert c["last_plan"]["applications"] == 5

    thu = weekplan.card(weekplan.load(home), jobs, sent, date(2026, 12, 10))
    assert not thu["search_today"] and thu["days_left"] == 1

    weekplan.skip_week(home, date(2026, 12, 14))
    nxt = weekplan.card(weekplan.load(home), jobs, sent, date(2026, 12, 15))
    assert nxt["skipped"] and not nxt["ask"] and nxt["plan"] is None
    assert [p["week"] for p in nxt["past"]] == ["2026-12-07", "2026-11-30"]


def test_board(board: Any) -> None:  # noqa: F811
    b, c, _ = board
    week = c.get("/api/today")["week"]
    assert week["ask"] and week["actual"]["applications"] == 0
    c.post("/api/week", {"applications": 3}, 400)  # no days
    every_day = list(weekplan.DAYS)
    got = c.post("/api/week", {"applications": 3, "messages": 1, "days": every_day})
    assert got["plan"]["applications"] == 3 and got["search_today"]
    b.app.run()
    j = b.app.store.list()[0]
    b.app.store.update(j.id, status="applied", applied=date.today().isoformat())
    b.contacts.log_sent("Ada Lovelace", "Acme")
    week = c.get("/api/today")["week"]
    assert week["actual"]["applications"] == 1 and week["actual"]["messages"] == 1
    assert c.post("/api/week/skip", {})["skipped"]
