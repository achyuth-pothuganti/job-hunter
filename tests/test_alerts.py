"""Faster alerts: the light check, saved searches, notifications and the schedule."""

from __future__ import annotations

import fcntl
import json
import plistlib
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from test_web import board  # noqa: F401  (fixture)

from jobhunt import alerts, config, explore


class Board:
    """A fake Greenhouse board whose jobs can change between checks."""

    def __init__(self) -> None:
        self.jobs: list[dict[str, Any]] = []
        self.urls: list[str] = []

    def add(self, n: int, title: str, text: str = "Python and Postgres. Contract role.") -> None:
        self.jobs.append({
            "absolute_url": f"https://boards.greenhouse.io/acme/jobs/{n}",
            "title": title,
            "company_name": "Acme",
            "location": {"name": "Remote, US"},
            "content": text,
            "first_published": date.today().isoformat(),
        })  # fmt: skip

    def __call__(self, url: str, **_: Any) -> str:
        self.urls.append(url)
        if url.endswith("/boards/acme"):
            return json.dumps({"name": "Acme"})
        if url.endswith("/boards/acme/jobs?content=true"):
            return json.dumps({"jobs": self.jobs})
        raise AssertionError(f"not a watched page: {url}")


@pytest.fixture
def setup(home: Path) -> Any:
    cfg = config.load(home)
    cfg.companies = ["greenhouse:acme"]
    store = explore.ListingStore(explore.store_path(cfg))
    yield cfg, store
    store.close()


def test_message() -> None:
    assert alerts.message(["Stripe", "Notion", "Stripe"]) == "3 new matches: Stripe, Notion"
    assert alerts.message(["A", "B", "C", "D"]) == "4 new matches: A, B, C..."
    assert alerts.message(["A"]) == "1 new match: A"


def test_only_new_matches_are_told(setup: Any) -> None:
    cfg, store = setup
    web = Board()
    web.add(1, "Senior Python Engineer")
    web.add(2, "Office Manager", "Run the office.")
    explore.refresh(cfg, store, fetch=web, sources=["portals"], find_more=False)
    alerts.add_search(cfg.root, "python", {"q": "python"}, {"texts": {"ex-q": "python"}},
                      store.max_id())  # fmt: skip

    told: list[tuple[str, str, str]] = []
    web.add(3, "Python Backend Developer")
    web.add(4, "Recruiter", "Hiring for our sales team.")
    report = alerts.check(cfg, store, fetch=web, notify=lambda *a: told.append(a))
    assert report.ok and report.matches == {"python": ["Acme"]}
    assert told == [("Job Hunter: python", "1 new match: Acme", alerts.link("python"))]
    assert told[0][2] == "http://127.0.0.1:8790/#alert=python"
    # only the watched career page was read: no job boards, no looking for companies
    assert all("greenhouse.io/v1/boards/acme" in u for u in web.urls)

    told.clear()
    again = alerts.check(cfg, store, fetch=web, notify=lambda *a: told.append(a))
    assert not told and again.lines == ["No new matches."]
    saved = alerts.load(cfg.root)["searches"][0]
    assert saved["last_new"] == 0 and saved["last_id"] == store.max_id()


def test_no_searches_and_the_shared_lock(setup: Any) -> None:
    cfg, store = setup
    web = Board()
    assert "No saved searches" in alerts.check(cfg, store, fetch=web).lines[0]
    assert web.urls == []
    alerts.add_search(cfg.root, "any", {}, None, 0)
    with open(cfg.root / ".daily.lock", "w") as f:  # the morning run holds it
        fcntl.flock(f, fcntl.LOCK_EX)
        report = alerts.check(cfg, store, fetch=web)
    assert not report.ok and "skipped" in report.lines[0] and web.urls == []


def test_saved_searches_are_checked(home: Path) -> None:
    with pytest.raises(ValueError, match="name"):
        alerts.add_search(home, "  ", {}, None, 0)
    alerts.add_search(home, "a", {"q": "go"}, None, 5)
    alerts.add_search(home, "a", {"q": "rust"}, None, 7)  # same name: replaced
    data = alerts.load(home)
    assert len(data["searches"]) == 1 and data["searches"][0]["filters"]["q"] == "rust"
    assert (home / "alerts.json").stat().st_mode & 0o777 == 0o600
    alerts.remove_search(home, "a")
    assert alerts.load(home)["searches"] == []


def test_schedule_hours_and_plist(home: Path, tmp_path: Path) -> None:
    assert alerts.hours(8, 20) == [8, 10, 12, 14, 16, 18, 20]
    assert alerts.hours(9, 12) == [9, 11]
    with pytest.raises(ValueError):
        alerts.hours(20, 8)
    calls: list[list[str]] = []

    def launchctl(args: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    cfg = config.load(home)
    agents = tmp_path / "agents"
    st = alerts.schedule(cfg, True, 9, 17, agents=agents, run=launchctl)
    assert st["on"] and st["from"] == 9 and calls[-1][0] == "bootstrap"
    plist = plistlib.loads(alerts.plist_path(agents).read_bytes())
    assert plist["Label"] == alerts.LABEL
    assert plist["ProgramArguments"][-2:] == ["alerts", "--notify"]
    times = plist["StartCalendarInterval"]
    assert {t["Weekday"] for t in times} == {1, 2, 3, 4, 5}
    assert sorted({t["Hour"] for t in times}) == [9, 11, 13, 15, 17]
    assert plist["StandardOutPath"].endswith("alerts.log")
    assert alerts.schedule(cfg, False, agents=agents, run=launchctl)["on"] is False
    assert not alerts.plist_path(agents).exists()


def test_board_endpoints(board: Any, tmp_path: Path) -> None:  # noqa: F811
    b, c, _ = board
    b.launch_agents = tmp_path / "agents"
    b.launchctl = lambda args: subprocess.CompletedProcess(args, 0, "", "")
    assert c.get("/api/alerts")["on"] is False
    page = {"texts": {"ex-q": "python"}, "boxes": {"ex-hide-agency": True}}
    st = c.post("/api/alerts/searches", {"name": "py / remote", "filters": {"q": "python"},
                                          "page": page})  # fmt: skip
    assert [s["name"] for s in st["searches"]] == ["py / remote"]
    got = c.get("/api/alerts/searches/py%20%2F%20remote")
    assert got["page"] == page and got["filters"]["q"] == "python"
    assert c.call("GET", "/api/alerts/searches/nope")[0] == 404
    c.post("/api/alerts/searches", {"name": "", "filters": {}}, 400)
    assert c.post("/api/alerts", {"on": True, "from": 8, "to": 20})["on"] is True
    c.post("/api/alerts", {"on": True, "from": 20, "to": 8}, 400)
    st = c.post("/api/alerts/searches/remove", {"name": "py / remote"})
    assert st["searches"] == []
