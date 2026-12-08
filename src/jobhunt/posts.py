"""Hiring posts you saved: "We're hiring!" posts on LinkedIn (or anywhere) that may never
reach a job board.

You save them one at a time: the Chrome helper's "Save this post" reads the one post you
picked from your own screen (it never scrolls, searches or clicks anything on LinkedIn), or
you paste a post's text on the board. They stay on this Mac in ~/JobHunt/posts.db (readable
only by you). What a post says is read with plain rules, no AI: the roles, the company, the
place, what it says about visas and the links to apply. A rule can miss or misread a casual
post, so the post itself is always shown next to what was read.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from jobhunt import ranking, signals

STATUSES = ("new", "added", "done")
MAX_TEXT = 20_000

# --- reading a post --------------------------------------------------------------------

_ROLE_WORDS = (
    r"engineer|developer|programmer|analyst|scientist|designer|architect|intern|internship|"
    r"manager|consultant|administrator|specialist|researcher|recruiter|associate|"
    r"technician|lead|director|writer|coordinator|sre|devops"
)
_ROLE_LINE = re.compile(rf"\b({_ROLE_WORDS})s?\b", re.I)
_HIRING_FOR = re.compile(
    rf"\b(?:hiring|looking for|seeking|need|needs|open roles?(?: for)?|openings? for)\s+"
    rf"(?:an?\s+|our\s+|two\s+|several\s+|multiple\s+|\d+\s+)?"
    rf"((?:[\w+#./&-]+\s+){{0,4}}?(?:{_ROLE_WORDS})s?)\b",
    re.I,
)
_BULLET = re.compile("^[\\s•·\\-\u2013*>✅✔️👉🔹🔸▪️➡️📍💼🚀]+", re.U)
_CO_HIRING = re.compile(
    r"\b([A-Z][\w&.'-]*(?:\s+[A-Z][\w&.'-]*){0,3})\s+(?:is|are)\s+(?:now\s+)?hiring\b"
)
_CO_AT = re.compile(
    r"\b(?:hiring|join(?:ing)?(?: us)?|team|role|roles|openings?)\s+(?:at|@)\s+"
    r"([A-Z][\w&.'-]*(?:\s+[A-Z][\w&.'-]*){0,3})"
)
_HEADLINE_AT = re.compile(r"(?:\bat\b|@)\s*([A-Z][\w&.'-]*(?:\s+[A-Z][\w&.'-]*){0,3})")
_NOT_COMPANY = {"we", "our", "my", "the", "team", "linkedin", "i", "us", "this", "who", "hiring"}
_PLACE = re.compile(r"\b([A-Z][a-z]+(?:\s[A-Z][a-z]+){0,2}),\s([A-Z]{2})\b")
_WHERE = re.compile(r"\b(remote|hybrid|on-?site|in[\s-]office)\b", re.I)
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_URL = re.compile(r"https?://[^\s<>\"')\]]+")
_APPLY_HOSTS = re.compile(
    r"(greenhouse\.io|lever\.co|ashbyhq\.com|workable\.com|smartrecruiters\.com|"
    r"myworkdayjobs\.com|myworkdaysite\.com|icims\.com|jobvite\.com|bamboohr\.com|"
    r"paylocity\.com|rippling\.com|wellfound\.com|ycombinator\.com|/careers?\b|/jobs?\b|"
    r"linkedin\.com/jobs/view|lnkd\.in|forms\.gle|docs\.google\.com/forms)",
    re.I,
)


def _company(text: str, headline: str) -> str:
    for rule, where in ((_CO_HIRING, text), (_CO_AT, text), (_HEADLINE_AT, headline)):
        for m in rule.finditer(where or ""):
            name = m.group(1).strip(" .,'-")
            words = name.split()
            while words and words[-1].lower() in _NOT_COMPANY | {"is", "are"}:
                words.pop()
            name = " ".join(words)
            if name and name.lower() not in _NOT_COMPANY:
                return name[:80]
    return ""


def _roles(text: str) -> list[str]:
    found: list[str] = []
    for m in _HIRING_FOR.finditer(text):
        found.append(m.group(1))
    for line in text.splitlines():
        line = _BULLET.sub("", line).strip(" :-\u2013")
        words = line.split()
        if 1 <= len(words) <= 8 and _ROLE_LINE.search(line) and not line.endswith("?"):
            found.append(re.sub(r"\s*[(|].*$", "", line))
    out: list[str] = []
    for r in found:
        r = " ".join(r.split()).strip(" .,:;!")
        if r and not any(r.lower() == o.lower() for o in out):
            out.append(r[:90])
    return out[:6]


def links(text: str, extra: list[str] | None = None) -> list[str]:
    """Links in the post: ones to job pages and forms first, never profiles or hashtags."""
    seen: list[str] = []
    for u in [*(extra or []), *_URL.findall(text)]:
        u = u.strip().rstrip(".,;:!")
        parts = urlsplit(u)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            continue
        if re.search(r"linkedin\.com/(in|company|feed/hashtag|search|school)/", u):
            continue
        clean = urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
        if clean not in seen:
            seen.append(clean)
    return sorted(seen, key=lambda u: not _APPLY_HOSTS.search(u))[:10]


def job_link(url: str) -> bool:
    """A link worth reading as the job: a hiring system or careers page, not a form, a
    LinkedIn short link (it would mean reading LinkedIn) or a sign-up page."""
    if re.search(r"lnkd\.in|linkedin\.com|forms\.gle|docs\.google\.com", url, re.I):
        return False
    return bool(_APPLY_HOSTS.search(url))


def read(text: str, headline: str = "", extra_links: list[str] | None = None) -> dict[str, Any]:
    """What a post says, by plain rules: roles, company, places, workplace, job types, visa
    wording, links to apply and email addresses it gives."""
    visa, note = signals.visa("", text)
    places = list(dict.fromkeys(f"{c}, {s}" for c, s in _PLACE.findall(text)))[:4]
    where = sorted({w.lower().replace("-", "").replace(" ", "") for w in _WHERE.findall(text)})
    return {
        "roles": _roles(text),
        "company": _company(text, headline),
        "places": places,
        "workplace": [{"onsite": "on-site", "inoffice": "on-site"}.get(w, w) for w in where],
        "kinds": ranking.kinds("", "", text),
        "visa": visa,
        "visa_note": note,
        "links": links(text, extra_links),
        "emails": list(dict.fromkeys(_EMAIL.findall(text)))[:3],
    }


# --- storing them ----------------------------------------------------------------------


@dataclass(slots=True)
class Post:
    text: str
    url: str = ""
    author: str = ""
    headline: str = ""
    author_url: str = ""
    posted: str = ""  # what the post showed ("3d", "1w"), as written
    links: list[str] = field(default_factory=list)
    source: str = "linkedin"  # or "pasted"

    @classmethod
    def from_dict(cls, raw: dict[str, Any], source: str = "linkedin") -> Post:
        def s(key: str, n: int) -> str:
            return " ".join(str(raw.get(key) or "").split())[:n]

        text = str(raw.get("text") or "").replace("\r", "").strip()[:MAX_TEXT]
        if len(text) < 20:
            raise ValueError("That post has no text to save (open it and try again).")
        url = s("url", 500)
        if url and not re.match(r"^https?://", url):
            raise ValueError("A post's link starts with https://")
        extra = raw.get("links") if isinstance(raw.get("links"), list) else []
        return cls(
            text=text,
            url=url,
            author=s("author", 120),
            headline=s("headline", 300),
            author_url=link if re.match(r"^https?://", link := s("author_url", 500)) else "",
            posted=s("posted", 40),
            links=[str(x)[:500] for x in extra[:30]],
            source=source,
        )

    def key(self) -> str:
        """The post's link without its tracking, else a hash of its text."""
        if self.url:
            p = urlsplit(self.url)
            return urlunsplit((p.scheme, p.netloc.lower(), p.path.rstrip("/"), "", ""))
        return "text:" + hashlib.sha256(" ".join(self.text.split()).encode()).hexdigest()[:32]


def path(root: Path) -> Path:
    return root / "posts.db"


class PostStore:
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
            CREATE TABLE IF NOT EXISTS posts (
                id         INTEGER PRIMARY KEY,
                key        TEXT NOT NULL UNIQUE,
                url        TEXT NOT NULL,
                author     TEXT NOT NULL,
                headline   TEXT NOT NULL,
                author_url TEXT NOT NULL,
                posted     TEXT NOT NULL,
                text       TEXT NOT NULL,
                links      TEXT NOT NULL,  -- JSON list
                source     TEXT NOT NULL,
                saved      TEXT NOT NULL,
                status     TEXT NOT NULL DEFAULT 'new',
                job_id     INTEGER
            );
            """
        )

    def close(self) -> None:
        self._conn.close()

    def save(self, post: Post, day: str | None = None) -> tuple[dict[str, Any], bool]:
        """Store a post; saving it again keeps the longer text (you opened "…more")."""
        key = post.key()
        with self._lock, self._conn as c:
            old = c.execute("SELECT * FROM posts WHERE key = ?", (key,)).fetchone()
            if old is None:
                cur = c.execute(
                    "INSERT INTO posts (key, url, author, headline, author_url, posted, text, "
                    "links, source, saved) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (key, post.url, post.author, post.headline, post.author_url, post.posted,
                     post.text, json.dumps(post.links), post.source,
                     day or date.today().isoformat()),
                )  # fmt: skip
                post_id, new = cur.lastrowid, True
            else:
                post_id, new = old["id"], False
                if len(post.text) > len(old["text"]):
                    c.execute(
                        "UPDATE posts SET text = ?, links = ? WHERE id = ?",
                        (post.text, json.dumps(post.links or json.loads(old["links"])), post_id),
                    )
        return self.get(int(post_id or 0)) or {}, new

    def get(self, post_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
        return _shown(row) if row else None

    def list(self, status: str = "") -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM posts WHERE ? = '' OR status = ? ORDER BY id DESC",
                (status, status),
            ).fetchall()
        return [_shown(r) for r in rows]

    def mark(self, post_id: int, status: str, job_id: int | None = None) -> dict[str, Any]:
        if status not in STATUSES:
            raise ValueError(f"Mark it as one of: {', '.join(STATUSES)}.")
        with self._lock, self._conn as c:
            c.execute(
                "UPDATE posts SET status = ?, job_id = COALESCE(?, job_id) WHERE id = ?",
                (status, job_id, post_id),
            )
        got = self.get(post_id)
        if got is None:
            raise KeyError(post_id)
        return got

    def remove(self, post_id: int) -> None:
        with self._lock, self._conn as c:
            c.execute("DELETE FROM posts WHERE id = ?", (post_id,))

    def counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute("SELECT status, count(*) FROM posts GROUP BY status")
            got = dict(rows.fetchall())
        return {s: got.get(s, 0) for s in STATUSES}


def _shown(row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    out.pop("key")
    out["links"] = json.loads(out["links"] or "[]")
    out["read"] = read(out["text"], out["headline"], out["links"])
    return out
