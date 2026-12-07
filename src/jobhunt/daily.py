"""The morning run: refresh Explore, run your saved searches, tell you what's waiting.

`jobhunt daily` does it once. `jobhunt schedule on --at 07:30` makes macOS run it every
weekday morning (a LaunchAgent in ~/Library/LaunchAgents; if the Mac is asleep then, it
runs when it wakes). It never applies to anything: it finds, scores and tailors, and you
decide and press Submit.
"""

from __future__ import annotations

import fcntl
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from jobhunt import crawl, explore, mail, tracking
from jobhunt.app import App, RunSummary
from jobhunt.config import Config

LABEL = "com.jobhunt.daily"
DEFAULT_TIME = "07:30"


@dataclass(slots=True)
class DailyReport:
    at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    ok: bool = True
    new_listings: int = 0  # Explore: remote + contract + US, not on your board
    new_jobs: int = 0  # added to your board by your searches
    tailored: int = 0
    ready: int = 0  # meet your ATS rule, not applied yet
    follow_ups: int = 0
    suggestions: int = 0  # status updates suggested from your email
    lines: list[str] = field(default_factory=list)

    def headline(self) -> str:
        if not self.ok:
            return "The morning run had a problem: open the board for details."
        bits = [
            f"{self.ready} ready to apply" if self.ready else "",
            f"{self.follow_ups} follow-up{'s' if self.follow_ups != 1 else ''} due"
            if self.follow_ups
            else "",
            f"{self.suggestions} suggested update{'s' if self.suggestions != 1 else ''} from email"
            if self.suggestions
            else "",
            f"{self.new_listings} new in Explore" if self.new_listings else "",
            f"{self.new_jobs} new on your board" if self.new_jobs else "",
        ]
        return ", ".join(b for b in bits if b) or "Nothing new this morning."


def report_path(root: Path) -> Path:
    return root / "daily.json"


def last_report(root: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(report_path(root).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


@contextmanager
def _only_one(root: Path) -> Iterator[bool]:
    """True if no other morning run is going (the schedule and the board's button)."""
    with open(root / ".daily.lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _matching(rows: list[dict[str, Any]], cfg: Any) -> list[dict[str, Any]]:
    return [r for r in rows if explore.wanted(r, cfg)]


def run(
    app: App,
    listings: explore.ListingStore,
    *,
    find_jobs: bool = True,
    fetch: Callable[[str], str] | None = None,
    say: Callable[[str], None] = print,
    today: date | None = None,
    mail_connect: mail.Connect | None = None,
) -> DailyReport:
    today = today or date.today()
    out = DailyReport()
    with _only_one(app.cfg.root) as alone:
        if not alone:
            out.ok = False
            out.lines.append("Another morning run is already going.")
            say(out.lines[-1])
            return out
        on_board = {j.url for j in app.store.list()}
        before = {r["id"] for r in listings.rows()}
        if crawl.seed_due(listings, today):
            say("Weekly: looking for more company career pages in Common Crawl...")
            try:
                seeded = crawl.seed(listings, fetch=fetch, crawls=1, pages=1, check=100, say=say)
                out.lines.append(f"Career pages: {seeded.text()}")
            except Exception as exc:  # never stops the rest of the run
                out.lines.append(f"Common Crawl look-up failed: {exc}")
        say("Refreshing Explore (free job sites, no AI)...")
        try:
            rep = explore.refresh(
                app.cfg, listings, fetch=fetch, board_jobs=app.store.list(), say=say
            )
            out.lines.append(f"Explore: {rep.text()}")
            out.lines += [f"Note: {e}" for e in rep.errors[:5]]
            for line in out.lines:
                say(line)
        except Exception as exc:  # one bad source shouldn't stop the searches
            out.ok = False
            out.lines.append(f"Explore refresh failed: {exc}")
            say(out.lines[-1])
        fresh = [r for r in _matching(listings.rows(), app.cfg) if r["id"] not in before]
        out.new_listings = sum(1 for r in fresh if r["url"] not in on_board)
        if find_jobs:
            say("Running your saved searches (scores and tailors with Claude)...")
            try:
                summary: RunSummary = app.run()
                out.new_jobs = summary.added
                out.tailored = len(summary.tailored)
                said = len(out.lines)
                out.lines.append(
                    f"Searches: {summary.added} new, {summary.scored} scored, "
                    f"{len(summary.tailored)} tailored."
                )
                out.lines += [f"Note: {e}" for e in summary.errors[:5]]
                for line in out.lines[said:]:
                    say(line)
            except Exception as exc:
                out.ok = False
                out.lines.append(f"Searches failed: {exc}")
                say(out.lines[-1])
        if find_jobs and mail.load_settings(app.cfg.root).ready:
            said = len(out.lines)
            try:
                got = mail.check(app, listings, connect=mail_connect or mail.gmail, say=say)
                out.suggestions = got.suggestions
                out.lines.append(f"Gmail: {got.text()}")
                out.lines += [f"Note: {e}" for e in got.errors]
            except mail.MailError as exc:  # the rest of the run still counts
                out.lines.append(f"Gmail check failed: {exc}")
            for line in out.lines[said:]:
                say(line)
        jobs = app.store.list()
        out.ready = sum(1 for j in jobs if j.status == "ready" and _passes(app, j))
        out.follow_ups = sum(
            1 for j in jobs if (d := tracking.follow_up_due(j)) is not None and d <= today
        )
        out.lines.insert(0, out.headline())
        _save(app.cfg.root, out)
        return out


def _passes(app: App, job: Any) -> bool:
    try:
        app.check_can_apply(job)
    except Exception:
        return False
    return True


def _save(root: Path, report: DailyReport) -> None:
    path = report_path(root)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(report) | {"headline": report.headline()}, indent=2))
    tmp.replace(path)


def notify(text: str, title: str = "Job Hunter") -> None:
    """A macOS notification (Notification Center). Quietly does nothing elsewhere."""
    if sys.platform != "darwin":
        return
    script = f"display notification {json.dumps(text)} with title {json.dumps(title)}"
    subprocess.run(["osascript", "-e", script], check=False, capture_output=True)


# --- the schedule (launchd) ------------------------------------------------------------

Runner = Callable[[list[str]], subprocess.CompletedProcess[str]]


def _launchctl(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["launchctl", *args], check=False, capture_output=True, text=True)


def plist_path(agents: Path | None = None) -> Path:
    return (agents or Path.home() / "Library" / "LaunchAgents") / f"{LABEL}.plist"


def parse_time(value: str) -> tuple[int, int]:
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", value.strip())
    if not m:
        raise ValueError("Give the time as HH:MM, for example 07:30")
    return int(m.group(1)), int(m.group(2))


def plist(cfg: Config, hour: int, minute: int) -> dict[str, Any]:
    # launchd starts with a bare PATH: keep the folders that hold claude and python.
    dirs = [str(Path(sys.executable).parent)]
    claude = shutil.which("claude")
    if claude:
        dirs.append(str(Path(claude).parent))
    dirs += ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
    path = ":".join(dict.fromkeys(dirs))
    log = str(cfg.root / "daily.log")
    return {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, "-m", "jobhunt.cli", "daily", "--notify"],
        "StartCalendarInterval": [
            {"Weekday": d, "Hour": hour, "Minute": minute} for d in range(1, 6)
        ],
        "EnvironmentVariables": {"PATH": path, "JOBHUNT_HOME": str(cfg.root)},
        "StandardOutPath": log,
        "StandardErrorPath": log,
        "ProcessType": "Background",
    }


def schedule_status(agents: Path | None = None) -> dict[str, Any]:
    path = plist_path(agents)
    try:
        data = plistlib.loads(path.read_bytes())
        first = data["StartCalendarInterval"][0]
        when = f"{first['Hour']:02d}:{first['Minute']:02d}"
        return {"on": True, "time": when, "days": "Mon\u2013Fri"}
    except (OSError, ValueError, KeyError, IndexError, plistlib.InvalidFileException):
        return {"on": False, "time": DEFAULT_TIME, "days": "Mon\u2013Fri"}


def schedule_on(
    cfg: Config, at: str = DEFAULT_TIME, *, agents: Path | None = None, run: Runner = _launchctl
) -> dict[str, Any]:
    hour, minute = parse_time(at)
    path = plist_path(agents)
    path.parent.mkdir(parents=True, exist_ok=True)
    domain = f"gui/{os.getuid()}"
    run(["bootout", domain, str(path)])  # replace an older schedule; fails if none
    path.write_bytes(plistlib.dumps(plist(cfg, hour, minute)))
    done = run(["bootstrap", domain, str(path)])
    if done.returncode != 0:
        raise RuntimeError(f"macOS didn't accept the schedule: {done.stderr.strip()}")
    return schedule_status(agents)


def schedule_off(*, agents: Path | None = None, run: Runner = _launchctl) -> dict[str, Any]:
    path = plist_path(agents)
    if path.exists():
        run(["bootout", f"gui/{os.getuid()}", str(path)])
        path.unlink()
    return schedule_status(agents)
