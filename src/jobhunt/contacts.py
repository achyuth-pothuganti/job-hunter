"""People you know, so Explore and Today can say "you know 2 people at Acme".

The list comes from files you get yourself: LinkedIn's own data download (Settings > Data
privacy > Get a copy of your data > Connections, a Connections.csv). Job Hunter never logs in
to LinkedIn and never looks anyone up. The contacts stay on this Mac in ~/JobHunt/contacts.db
(readable only by you) and are never sent anywhere; "Draft with Claude" (outreach.py) sends
one person's position, never their name.

Matching is by company name only: the company your contact listed on LinkedIn when you
downloaded the file, compared with the listing's company the way discovery compares names
("Acme Data, Inc." = "AcmeData"; "Palantir Technologies" = "Palantir"). People change jobs,
so a match is a reason to check, not a fact.
"""

from __future__ import annotations

import csv
import io
import os
import sqlite3
import threading
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from jobhunt import discover

# Reported by several outlets (not confirmed by LinkedIn): data downloads requested from this
# day may leave out Company and Position, which matching needs.
EXPORT_CHANGE = "2026-12-20"
MAX_SHOWN = 3  # names shown on a card
NUDGE_AFTER = 7  # days without a reply before Today suggests one follow-up (then it stops)
OUTREACH_MARKS = ("nudged", "replied", "closed")


@dataclass(slots=True)
class Contact:
    first: str
    last: str
    url: str = ""
    email: str = ""
    company: str = ""
    position: str = ""
    connected: str = ""

    @property
    def name(self) -> str:
        return " ".join(x for x in (self.first, self.last) if x)


@dataclass(slots=True)
class ImportReport:
    read: int = 0
    with_company: int = 0
    added: int = 0
    updated: int = 0
    note: str = ""

    def text(self) -> str:
        out = (
            f"{self.read:,} contacts read ({self.with_company:,} with a company): "
            f"{self.added:,} new, {self.updated:,} updated."
        )
        return f"{out} {self.note}".strip()


def keys(company: str) -> set[str]:
    """The forms of a company name that count as the same company."""
    if not company.strip():
        return set()
    out = {discover.name_key(company), "".join(discover.core_words(company))}
    return {k for k in out if len(k) >= 2}


def parse(text: str) -> list[Contact]:
    """Contacts from LinkedIn's Connections.csv (its "Notes:" lines on top are skipped).
    Files without Company/Position columns still load; they just can't be matched."""
    text = text.lstrip("﻿")
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.lower().startswith("first name")), None)
    if start is None:
        raise ValueError(
            "That doesn't look like LinkedIn's Connections.csv (no 'First Name' header)."
        )
    rows = csv.DictReader(io.StringIO("\n".join(lines[start:])))
    out = []
    for row in rows:
        get = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
        first, last = get.get("first name", ""), get.get("last name", "")
        if not (first or last):
            continue
        out.append(
            Contact(
                first=first[:80],
                last=last[:80],
                url=get.get("url", "")[:300],
                email=get.get("email address", "")[:200],
                company=get.get("company", "")[:200],
                position=get.get("position", "")[:200],
                connected=get.get("connected on", "")[:40],
            )
        )
    return out


def read_file(path: Path) -> str:
    """The Connections.csv text from the file you downloaded: the .csv, or the .zip it came in."""
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as z:
            name = next((n for n in z.namelist() if n.lower().endswith("connections.csv")), None)
            if name is None:
                raise ValueError("No Connections.csv in that .zip: ask LinkedIn for Connections.")
            return z.read(name).decode("utf-8", errors="replace")
    return path.read_text(encoding="utf-8", errors="replace")


def path(root: Path) -> Path:
    return root / "contacts.db"


class ContactStore:
    def __init__(self, file: Path) -> None:
        file.parent.mkdir(parents=True, exist_ok=True)
        new = not file.exists()
        self._conn = sqlite3.connect(file, check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        if new:
            os.chmod(file, 0o600)
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS contacts (
                id        TEXT PRIMARY KEY,  -- the LinkedIn profile link, else name|company
                first     TEXT NOT NULL,
                last      TEXT NOT NULL,
                url       TEXT NOT NULL,
                email     TEXT NOT NULL,
                company   TEXT NOT NULL,
                position  TEXT NOT NULL,
                connected TEXT NOT NULL,
                source    TEXT NOT NULL,
                added     TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS company_keys (
                key        TEXT NOT NULL,
                contact_id TEXT NOT NULL REFERENCES contacts(id) ON DELETE CASCADE,
                PRIMARY KEY (key, contact_id)
            );
            -- The messages you sent (yourself) to people, so Today can suggest one nudge.
            CREATE TABLE IF NOT EXISTS outreach (
                id      INTEGER PRIMARY KEY,
                name    TEXT NOT NULL,
                company TEXT NOT NULL DEFAULT '',
                url     TEXT NOT NULL DEFAULT '',
                job_id  INTEGER,
                how     TEXT NOT NULL DEFAULT '',  -- how you know them
                sent    TEXT NOT NULL,
                nudged  TEXT NOT NULL DEFAULT '',
                replied TEXT NOT NULL DEFAULT '',
                closed  TEXT NOT NULL DEFAULT ''
            );
            """
        )
        self._conn.execute("PRAGMA foreign_keys = ON")

    def close(self) -> None:
        self._conn.close()

    def add(self, people: Iterable[Contact], source: str = "linkedin") -> ImportReport:
        out = ImportReport()
        today = date.today().isoformat()
        with self._lock, self._conn as c:
            for p in people:
                out.read += 1
                out.with_company += bool(p.company)
                cid = p.url or f"{p.name.lower()}|{p.company.lower()}"
                old = c.execute("SELECT company FROM contacts WHERE id = ?", (cid,)).fetchone()
                # A later file without companies (LinkedIn's reduced export) keeps the
                # company and position you imported before.
                c.execute(
                    "INSERT INTO contacts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET first = excluded.first, last = excluded.last, "
                    "email = CASE WHEN excluded.email != '' THEN excluded.email ELSE email END, "
                    "company = CASE WHEN excluded.company != '' THEN excluded.company "
                    "ELSE company END, position = CASE WHEN excluded.company != '' "
                    "THEN excluded.position ELSE position END, connected = excluded.connected",
                    (cid, p.first, p.last, p.url, p.email, p.company, p.position,
                     p.connected, source, today),
                )  # fmt: skip
                if p.company:
                    c.execute("DELETE FROM company_keys WHERE contact_id = ?", (cid,))
                    c.executemany(
                        "INSERT OR IGNORE INTO company_keys VALUES (?, ?)",
                        [(k, cid) for k in keys(p.company)],
                    )
                if old:
                    out.updated += 1
                else:
                    out.added += 1
        if out.read and not out.with_company:
            out.note = (
                "This file has no companies (LinkedIn may have left them out), so Job Hunter "
                "can't tell where these people work. Contacts already imported keep theirs."
            )
        return out

    def count(self) -> dict[str, int]:
        with self._lock:
            row = self._conn.execute("SELECT count(*), SUM(company != '') FROM contacts").fetchone()
        return {"contacts": row[0] or 0, "with_company": row[1] or 0}

    def forget(self) -> None:
        with self._lock, self._conn as c:
            c.execute("DELETE FROM company_keys")
            c.execute("DELETE FROM contacts")

    # --- the outreach log -------------------------------------------------------------

    def log_sent(
        self,
        name: str,
        company: str = "",
        *,
        url: str = "",
        job_id: int | None = None,
        how: str = "",
        day: str | None = None,
    ) -> dict[str, Any]:
        """You sent someone a message (Job Hunter never sends anything)."""
        name = " ".join(name.split())[:120]
        if not name:
            raise ValueError("Whose message was it? Give their name.")
        with self._lock, self._conn as c:
            cur = c.execute(
                "INSERT INTO outreach (name, company, url, job_id, how, sent) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (name, " ".join(company.split())[:120], url.strip()[:300], job_id,
                 " ".join(how.split())[:200], day or date.today().isoformat()),
            )  # fmt: skip
            row = c.execute("SELECT * FROM outreach WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def mark(self, entry_id: int, what: str, day: str | None = None) -> dict[str, Any]:
        """nudged (you followed up once), replied, or closed (stop reminding me)."""
        if what not in OUTREACH_MARKS:
            raise ValueError(f"Mark it as one of: {', '.join(OUTREACH_MARKS)}.")
        with self._lock, self._conn as c:
            c.execute(
                f"UPDATE outreach SET {what} = ? WHERE id = ?",
                (day or date.today().isoformat(), entry_id),
            )
            row = c.execute("SELECT * FROM outreach WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            raise KeyError(entry_id)
        return dict(row)

    def remove_entry(self, entry_id: int) -> None:
        with self._lock, self._conn as c:
            c.execute("DELETE FROM outreach WHERE id = ?", (entry_id,))

    def outreach(self, *, job_id: int | None = None, company: str = "") -> list[dict[str, Any]]:
        """The log, newest first: everything, or for one job and its company."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM outreach ORDER BY sent DESC, id DESC"
            ).fetchall()
        out = [dict(r) for r in rows]
        if job_id is None and not company:
            return out
        want = keys(company)
        return [
            r for r in out
            if (job_id is not None and r["job_id"] == job_id) or (want & keys(r["company"]))
        ]  # fmt: skip

    def nudges_due(self, today: date | None = None) -> list[dict[str, Any]]:
        """Messages with no reply after NUDGE_AFTER days and no follow-up yet: one nudge,
        then Job Hunter stops reminding you."""
        today = today or date.today()
        before = (today - timedelta(days=NUDGE_AFTER)).isoformat()
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM outreach WHERE sent <= ? AND nudged = '' AND replied = '' "
                "AND closed = '' ORDER BY sent",
                (before,),
            ).fetchall()
        return [dict(r) | {"days": (today - date.fromisoformat(r["sent"][:10])).days} for r in rows]

    def at(self, companies: Iterable[str]) -> dict[str, list[dict[str, str]]]:
        """For each company name given (as written on listings or jobs): the people you know
        there, by company name only."""
        names = {n for n in companies if n}
        want: dict[str, set[str]] = {}
        for n in names:
            for k in keys(n):
                want.setdefault(k, set()).add(n)
        if not want:
            return {}
        out: dict[str, list[dict[str, str]]] = {}
        with self._lock:
            c = self._conn
            c.execute("CREATE TEMP TABLE IF NOT EXISTS wanted (key TEXT PRIMARY KEY)")
            c.execute("DELETE FROM temp.wanted")
            c.executemany("INSERT OR IGNORE INTO temp.wanted VALUES (?)", [(k,) for k in want])
            c.commit()  # else this connection keeps an old snapshot (see explore.search)
            rows = c.execute(
                "SELECT DISTINCT k.key, p.id, p.first, p.last, p.position, p.url, p.company "
                "FROM company_keys k JOIN temp.wanted w ON w.key = k.key "
                "JOIN contacts p ON p.id = k.contact_id ORDER BY p.first, p.last"
            ).fetchall()
        seen: dict[str, set[str]] = {}
        for r in rows:
            for n in want[r["key"]]:
                if r["id"] in seen.setdefault(n, set()):
                    continue
                seen[n].add(r["id"])
                out.setdefault(n, []).append({
                    "name": " ".join(x for x in (r["first"], r["last"]) if x),
                    "position": r["position"],
                    "company": r["company"],
                    "url": r["url"],
                })  # fmt: skip
        return out


def summary(people: list[dict[str, Any]]) -> str:
    """'Jane Doe (Engineer), Sam Lee and 2 more'."""
    shown = [
        f"{p['name']} ({p['position']})" if p.get("position") else p["name"]
        for p in people[:MAX_SHOWN]
    ]
    more = len(people) - len(shown)
    return ", ".join(shown) + (f" and {more} more" if more > 0 else "")
