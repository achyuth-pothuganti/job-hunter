"""The OPT clock: unemployment days against 90 (150 with STEM), reports due within 10 days,
and E-Verify answers you record."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest
from test_web import board  # noqa: F401  (fixture)

from jobhunt import opt


def test_clock_counts_days_without_work(home: Path) -> None:
    assert opt.clock(opt.load(home)) == {"on": False}
    opt.update(home, {"start": "2026-06-01", "end": "2027-05-31"})
    assert (home / "opt.json").stat().st_mode & 0o777 == 0o600
    c = opt.clock(opt.load(home), date(2026, 7, 10))
    assert (c["used"], c["left"], c["limit"]) == (40, 50, 90)  # 1 June to 10 July
    assert c["runs_out"] == "2026-08-29" and c["level"] == "ok" and not c["working_now"]

    opt.add_job(home, "Acme", "2026-07-01", "2026-07-20")
    c = opt.clock(opt.load(home), date(2026, 8, 1))
    assert c["used"] == 30 + 12  # June, then 21 July to 1 August
    assert [(r["what"], r["by"], r["late"]) for r in c["reports"]] == [
        ("started", "2026-07-11", True), ("ended", "2026-07-30", True),
    ]  # fmt: skip
    opt.change_job(home, 0, {"reported_start": True, "reported_end": True})
    assert opt.clock(opt.load(home), date(2026, 8, 1))["reports"] == []

    opt.add_job(home, "Globex", "2026-08-03")  # still there
    c = opt.clock(opt.load(home), date(2026, 8, 5))
    assert c["working_now"] and c["runs_out"] == "" and c["used"] == 30 + 12 + 1
    [r] = c["reports"]
    assert r["employer"] == "Globex" and r["by"] == "2026-08-13" and not r["late"]
    opt.change_job(home, 1, {"end": "2026-08-04"})
    c = opt.clock(opt.load(home), date(2026, 9, 25))
    assert c["used"] == 43 + 52 and c["left"] == 0 and c["level"] == "bad"

    opt.update(home, {"start": "2026-06-01", "end": "2027-05-31", "stem": True})
    c = opt.clock(opt.load(home), date(2026, 9, 25))
    assert c["limit"] == 150 and c["left"] == 55 and c["stem"]
    assert opt.clock(opt.load(home), date(2026, 5, 1))["started"] is False
    assert opt.clock(opt.load(home), date(2027, 6, 2))["over"] is True


def test_changes_are_checked(home: Path) -> None:
    with pytest.raises(ValueError, match="date like"):
        opt.update(home, {"start": "June 1"})
    with pytest.raises(ValueError, match="before its start"):
        opt.update(home, {"start": "2026-06-01", "end": "2026-05-01"})
    with pytest.raises(ValueError):
        opt.add_job(home, "", "2026-06-01")
    with pytest.raises(ValueError):
        opt.add_job(home, "Acme", "2026-06-05", "2026-06-01")
    opt.add_job(home, "Acme", "2026-06-05")
    with pytest.raises(KeyError):
        opt.change_job(home, 3, {"remove": True})
    opt.change_job(home, 0, {"remove": True})
    assert opt.load(home)["jobs"] == []


def test_everify_answers(home: Path) -> None:
    opt.set_everify(home, "Acme Data, Inc.", "enrolled", date(2026, 12, 8))
    data = opt.load(home)
    assert opt.everify_for(data, "AcmeData") == {
        "company": "Acme Data, Inc.", "answer": "enrolled", "day": "2026-12-08",
    }  # fmt: skip
    with pytest.raises(ValueError):
        opt.set_everify(home, "Acme", "maybe")
    opt.set_everify(home, "Acme Data", "")
    assert opt.everify_for(opt.load(home), "Acme Data") is None


def test_board(board: Any) -> None:  # noqa: F811
    b, c, _ = board
    assert c.get("/api/today")["opt"] is None
    c.post("/api/opt", {"start": "bad"}, 400)
    st = c.post("/api/opt", {"start": "2026-06-01", "stem": True})
    assert st["on"] and st["limit"] == 150
    st = c.post("/api/opt/jobs", {"employer": "Acme", "start": "2026-07-01"})
    assert st["jobs"][0]["employer"] == "Acme"
    c.post("/api/opt/jobs", {"employer": "Acme"}, 400)
    c.post("/api/opt/jobs/5", {"remove": True}, 404)
    today = c.get("/api/today")["opt"]
    assert today["working_now"] and today["used"] == 30
    b.app.run()
    job = b.app.store.list()[0]
    b.app.store.update(job.id, company="Acme")
    d = c.get(f"/api/jobs/{job.id}")
    assert d["stem_opt"] and d["everify"] is None and "e-verify.gov" in d["everify_page"]
    got = c.post("/api/opt/everify", {"company": "Acme", "answer": "enrolled"})
    assert got["everify"]["answer"] == "enrolled"
    assert c.get(f"/api/jobs/{job.id}")["everify"]["answer"] == "enrolled"
    c.post("/api/opt/everify", {"company": "Acme", "answer": "maybe"}, 400)
