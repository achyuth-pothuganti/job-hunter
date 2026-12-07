"""The job list: one SQLite file. The spreadsheet is generated from it."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

# new -> scored -> ready (resume tailored) -> applied -> replied -> interviewing -> offer
# Side exits: skipped (low fit, set automatically), not_interested, rejected, closed.
STATUSES = (
    "new",
    "scored",
    "ready",
    "applied",
    "replied",
    "interviewing",
    "offer",
    "rejected",
    "skipped",
    "not_interested",
    "closed",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id              INTEGER PRIMARY KEY,
    found           TEXT NOT NULL,
    site            TEXT,
    url             TEXT NOT NULL UNIQUE,
    url_direct      TEXT,
    title           TEXT NOT NULL,
    company         TEXT,
    location        TEXT,
    remote          INTEGER,
    job_type        TEXT,
    salary          TEXT,
    date_posted     TEXT,
    description     TEXT,
    search          TEXT,
    dedupe_key      TEXT,
    fit             INTEGER,
    verdict         TEXT,
    reasons         TEXT,
    keywords        TEXT NOT NULL DEFAULT '[]',
    preferred       TEXT NOT NULL DEFAULT '[]',
    missing         TEXT NOT NULL DEFAULT '[]',
    watch_out       TEXT,
    recruiter_name  TEXT,
    recruiter_email TEXT,
    recruiter_phone TEXT,
    resume_path     TEXT,
    ats             INTEGER,
    ats_required    INTEGER,
    ats_notes       TEXT,
    status          TEXT NOT NULL DEFAULT 'new',
    applied         TEXT,
    follow_up       TEXT,
    follow_ups      INTEGER NOT NULL DEFAULT 0,
    replied         TEXT,
    interviewed     TEXT,
    notes           TEXT,
    updated         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_dedupe ON jobs (dedupe_key);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs (status);
"""

ADDED_COLUMNS = {
    "preferred": "TEXT NOT NULL DEFAULT '[]'",
    "job_type": "TEXT",
    "ats_required": "INTEGER",
    "follow_up": "TEXT",  # when to follow up on an application with no reply
    "follow_ups": "INTEGER NOT NULL DEFAULT 0",
    "replied": "TEXT",  # first answer of any kind (reply, interview, rejection)
    "interviewed": "TEXT",
}

JSON_FIELDS = ("keywords", "preferred", "missing")


@dataclass(slots=True)
class Job:
    url: str
    title: str
    company: str | None = None
    location: str | None = None
    site: str | None = None
    url_direct: str | None = None
    remote: bool | None = None
    job_type: str | None = None
    salary: str | None = None
    date_posted: str | None = None
    description: str | None = None
    search: str | None = None
    id: int | None = None
    found: str | None = None
    fit: int | None = None
    verdict: str | None = None
    reasons: str | None = None
    keywords: list[str] = field(default_factory=list)
    preferred: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    watch_out: str | None = None
    recruiter_name: str | None = None
    recruiter_email: str | None = None
    recruiter_phone: str | None = None
    resume_path: str | None = None
    ats: int | None = None
    ats_required: int | None = None
    ats_notes: str | None = None
    status: str = "new"
    applied: str | None = None
    follow_up: str | None = None
    follow_ups: int = 0
    replied: str | None = None
    interviewed: str | None = None
    notes: str | None = None
    updated: str | None = None
    dedupe_key: str | None = None

    @property
    def apply_url(self) -> str:
        return self.url_direct or self.url

    def label(self) -> str:
        return f"#{self.id} {self.title} at {self.company or 'unknown company'}"


def normalize_url(url: str) -> str:
    """Drop tracking query strings so the same posting isn't stored twice."""
    parts = urlsplit(url.strip())
    keep_query = parts.query if "indeed.com" in parts.netloc else ""  # Indeed ids live there
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path.rstrip("/"), keep_query, ""))


def dedupe_key(company: str | None, title: str) -> str:
    def norm(s: str) -> str:
        return " ".join("".join(c if c.isalnum() else " " for c in s.lower()).split())

    return f"{norm(company or '')}|{norm(title)}"


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class JobStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        # One connection shared by the web UI's request threads, behind a lock. WAL lets a
        # background search write while the board reads.
        self._conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(jobs)")}
        for name, decl in ADDED_COLUMNS.items():  # databases made by older versions
            if name not in cols:
                self._conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {decl}")

    def close(self) -> None:
        self._conn.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock, self._conn:
            yield self._conn

    def _query(self, sql: str, args: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, tuple(args)).fetchall()

    def add(self, job: Job) -> int | None:
        """Store a newly found job. Returns its id, or None if it's already known."""
        url = normalize_url(job.url)
        key = dedupe_key(job.company, job.title)
        with self._tx() as c:
            seen = c.execute(
                "SELECT 1 FROM jobs WHERE url = ? OR dedupe_key = ?", (url, key)
            ).fetchone()
            if seen:
                return None
            cur = c.execute(
                """INSERT INTO jobs (found, site, url, url_direct, title, company, location,
                       remote, job_type, salary, date_posted, description, search, dedupe_key,
                       updated)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    date.today().isoformat(),
                    job.site,
                    url,
                    job.url_direct,
                    job.title,
                    job.company,
                    job.location,
                    None if job.remote is None else int(job.remote),
                    job.job_type,
                    job.salary,
                    job.date_posted,
                    job.description,
                    job.search,
                    key,
                    now(),
                ),
            )
            return cur.lastrowid

    def find(self, job: Job) -> Job | None:
        """The stored job with the same link, or the same company and title."""
        rows = self._query(
            "SELECT * FROM jobs WHERE url = ? OR dedupe_key = ? ORDER BY id LIMIT 1",
            (normalize_url(job.url), dedupe_key(job.company, job.title)),
        )
        return _to_job(rows[0]) if rows else None

    def has_url(self, url: str) -> bool:
        return bool(self._query("SELECT 1 FROM jobs WHERE url = ? LIMIT 1", (normalize_url(url),)))

    def get(self, job_id: int) -> Job | None:
        rows = self._query("SELECT * FROM jobs WHERE id = ?", (job_id,))
        return _to_job(rows[0]) if rows else None

    def list(self, statuses: Iterable[str] | None = None) -> list[Job]:
        sql = "SELECT * FROM jobs"
        args: list[Any] = []
        if statuses is not None:
            wanted = list(statuses)
            sql += f" WHERE status IN ({','.join('?' * len(wanted))})"
            args = wanted
        sql += " ORDER BY COALESCE(fit, -1) DESC, id"
        return [_to_job(r) for r in self._query(sql, args)]

    def update(self, job_id: int, **values: Any) -> None:
        if "status" in values and values["status"] not in STATUSES:
            raise ValueError(f"Unknown status {values['status']!r}. Use one of: {STATUSES}")
        for name in JSON_FIELDS:
            if name in values:
                values[name] = json.dumps(values[name])
        values["updated"] = now()
        cols = ", ".join(f"{k} = ?" for k in values)
        with self._tx() as c:
            c.execute(f"UPDATE jobs SET {cols} WHERE id = ?", (*values.values(), job_id))


def _to_job(row: sqlite3.Row) -> Job:
    data = dict(row)
    for name in JSON_FIELDS:
        data[name] = json.loads(data[name] or "[]")
    if data["remote"] is not None:
        data["remote"] = bool(data["remote"])
    return Job(**data)
