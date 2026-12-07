"""Faster alerts: a light check every 2 hours on weekdays for new jobs matching your saved
Explore searches. No AI.

It reads only the company career pages you watch (no job boards, no looking for new
companies), then runs each saved search over the listings that are new since its last
check, and shows a macOS notification ("3 new matches: Stripe, Notion..."). The schedule
is a LaunchAgent like the morning run's, and both take the same lock, so they never run
at the same time. It never applies to anything.
"""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from jobhunt import daily, explore
from jobhunt.config import Config

LABEL = "com.jobhunt.alerts"
EVERY_HOURS = 2
FROM_HOUR, TO_HOUR = 8, 20
BUDGET_SECONDS = 300  # reading career pages stops starting new ones after this long
MAX_SEARCHES = 20
BOARD = "http://127.0.0.1:8790"
_LOCK = threading.Lock()

Notify = Callable[[str, str, str], None]  # (title, text, link)


def path(root: Path) -> Path:
    return root / "alerts.json"


def load(root: Path) -> dict[str, Any]:
    try:
        data = json.loads(path(root).read_text())
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("on", False)
    data.setdefault("from", FROM_HOUR)
    data.setdefault("to", TO_HOUR)
    data.setdefault("searches", [])
    return data


def _save(root: Path, data: dict[str, Any]) -> None:
    tmp = path(root).with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(path(root))


def add_search(
    root: Path, name: str, filters: dict[str, Any], page: dict[str, Any] | None, last_id: int
) -> dict[str, Any]:
    """Save an Explore search for alerts (same name: replaced). Only listings that come
    after now count as new."""
    name = " ".join(str(name or "").split())[:60]
    if not name:
        raise ValueError("Give the search a name.")
    if not isinstance(filters, dict):
        raise ValueError("No filters to save.")
    clean = explore.Filters.from_dict(filters)  # what the server will run, checked now
    with _LOCK:
        data = load(root)
        rest = [s for s in data["searches"] if s.get("name") != name]
        if len(rest) >= MAX_SEARCHES:
            raise ValueError(f"At most {MAX_SEARCHES} saved searches.")
        rest.append({
            "name": name,
            "filters": {k: getattr(clean, k) for k in explore.Filters.__dataclass_fields__},
            "page": page if isinstance(page, dict) else {},  # the page's own filter state
            "last_id": int(last_id),
            "added": datetime.now().isoformat(timespec="seconds"),
        })  # fmt: skip
        data["searches"] = rest
        _save(root, data)
    return data


def remove_search(root: Path, name: str) -> dict[str, Any]:
    with _LOCK:
        data = load(root)
        data["searches"] = [s for s in data["searches"] if s.get("name") != name]
        _save(root, data)
    return data


def link(name: str, board: str = BOARD) -> str:
    """Opens Explore with this saved search (when the board is running)."""
    return f"{board}/#alert={quote(name)}"


@dataclass(slots=True)
class AlertReport:
    ok: bool = True
    read: str = ""
    matches: dict[str, list[str]] = field(default_factory=dict)  # search -> companies
    lines: list[str] = field(default_factory=list)


def message(companies: list[str]) -> str:
    names = list(dict.fromkeys(c for c in companies if c))
    n = len(companies)
    shown = ", ".join(names[:3]) + ("..." if len(names) > 3 else "")
    return f"{n} new match{'es' if n != 1 else ''}" + (f": {shown}" if shown else "")


def check(
    cfg: Config,
    listings: explore.ListingStore,
    *,
    fetch: explore.Fetch | None = None,
    notify: Notify | None = None,
    on_board: dict[str, int] | None = None,
    say: Callable[[str], None] = lambda _m: None,
) -> AlertReport:
    """Read the watched career pages, then tell about new matches for each saved search."""
    out = AlertReport()
    data = load(cfg.root)
    if not data["searches"]:
        out.lines.append("No saved searches: save one in Explore (Save search for alerts).")
        return out
    with daily._only_one(cfg.root) as alone:
        if not alone:
            out.ok = False
            out.lines.append("The morning run (or another check) is going; skipped this time.")
            return out
        say("Reading the company career pages you watch (no AI)...")
        try:
            rep = explore.refresh(
                cfg, listings, fetch=fetch, sources=["portals"], find_more=False,
                budget=BUDGET_SECONDS, say=say,
            )  # fmt: skip
            out.read = rep.text()
        except Exception as exc:  # still tell about what came in since the last check
            out.read = f"Reading career pages failed: {exc}"
        newest = listings.max_id()
        on_board = on_board or {}  # jobs already on your board ("hide on board" works)
        with _LOCK:
            data = load(cfg.root)
            for s in data["searches"]:
                f = explore.Filters.from_dict(s.get("filters") or {})
                f.since_id = int(s.get("last_id") or 0)
                got = listings.search(f, on_board=on_board, limit=200)
                companies = [r["company"] for r in got["items"]]
                s["last_id"] = newest
                s["last_check"] = datetime.now().isoformat(timespec="seconds")
                s["last_new"] = got["total"]
                if got["total"]:
                    out.matches[s["name"]] = companies[: got["total"]]
                    text = message(companies)
                    out.lines.append(f"{s['name']}: {text}")
                    if notify:
                        notify(f"Job Hunter: {s['name']}", text, link(s["name"]))
            data["last_check"] = datetime.now().isoformat(timespec="seconds")
            _save(cfg.root, data)
        if not out.matches:
            out.lines.append("No new matches.")
    return out


def notify_mac(title: str, text: str, url: str) -> None:
    """A macOS notification. With terminal-notifier installed, clicking it opens Explore
    with the search; otherwise it says where to look."""
    tool = shutil.which("terminal-notifier")
    if tool:
        subprocess.run(
            [tool, "-title", title, "-message", text, "-open", url, "-group", title],
            check=False,
            capture_output=True,
        )
        return
    daily.notify(f"{text}. Open Job Hunter, Explore: {url}", title)


# --- the schedule (launchd) ------------------------------------------------------------


def plist_path(agents: Path | None = None) -> Path:
    return (agents or Path.home() / "Library" / "LaunchAgents") / f"{LABEL}.plist"


def hours(start: int, end: int) -> list[int]:
    """Every EVERY_HOURS hours from start to end, both included when they fit."""
    if not (0 <= start <= 23 and 0 <= end <= 23) or end < start:
        raise ValueError("The hours go from 0 to 23, and 'from' comes before 'to'.")
    return list(range(start, end + 1, EVERY_HOURS))


def plist(cfg: Config, start: int, end: int) -> dict[str, Any]:
    base = daily.plist(cfg, start, 0)  # the same program, PATH and log
    base["Label"] = LABEL
    base["ProgramArguments"] = [*base["ProgramArguments"][:3], "alerts", "--notify"]
    base["StartCalendarInterval"] = [
        {"Weekday": d, "Hour": h, "Minute": 0} for d in range(1, 6) for h in hours(start, end)
    ]
    base["StandardOutPath"] = base["StandardErrorPath"] = str(cfg.root / "alerts.log")
    return base


def status(root: Path, agents: Path | None = None) -> dict[str, Any]:
    data = load(root)
    return {
        "on": bool(data["on"]) and plist_path(agents).exists(),
        "from": data["from"],
        "to": data["to"],
        "every": EVERY_HOURS,
        "searches": [
            {k: s.get(k) for k in ("name", "last_check", "last_new", "added")}
            for s in data["searches"]
        ],
        "last_check": data.get("last_check"),
    }


def schedule(
    cfg: Config,
    on: bool,
    start: int = FROM_HOUR,
    end: int = TO_HOUR,
    *,
    agents: Path | None = None,
    run: daily.Runner = daily._launchctl,
) -> dict[str, Any]:
    """Turn the alerts schedule on (weekdays, every 2 hours from `start` to `end`) or off."""
    times = hours(int(start), int(end))
    target = plist_path(agents)
    domain = f"gui/{os.getuid()}"
    if target.exists():
        run(["bootout", domain, str(target)])
    if on:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(plistlib.dumps(plist(cfg, times[0], times[-1])))
        done = run(["bootstrap", domain, str(target)])
        if done.returncode != 0:
            raise RuntimeError(f"macOS didn't accept the schedule: {done.stderr.strip()}")
    elif target.exists():
        target.unlink()
    with _LOCK:
        data = load(cfg.root)
        data.update({"on": bool(on), "from": int(start), "to": int(end)})
        _save(cfg.root, data)
    return status(cfg.root, agents)
