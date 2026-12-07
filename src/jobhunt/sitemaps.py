"""Any company careers site, the way Google for Jobs reads them: its sitemap and the
schema.org JobPosting record on each job page.

A site that isn't on a known hiring system is read like this: robots.txt first (its
Disallow rules are followed, and it names the sitemaps), then the sitemaps, keeping the
addresses that look like job pages (/jobs/..., /careers/..., /positions/...). Each job page
counts only if it has a JobPosting record (posting.from_jsonld). At most SITE_PAGES pages a
site a day, two requests at a time; a 403 or "too many requests" stops reading that site.
Nothing logs in or applies.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from html import unescape
from urllib.parse import urlsplit

from jobhunt.db import Job
from jobhunt.posting import PostingError, from_jsonld

Fetch = Callable[..., str]
Known = Callable[[str], bool]

SITE_PAGES = 200  # job pages read per site per day
SITEMAP_FILES = 12  # sitemap files read per site (an index can list many)
AT_ONCE = 2  # requests at a time to one site
AGENT = "jobhunter"  # the robots.txt group that applies to us (besides *)
JOB_PATH = re.compile(
    r"/(jobs?|careers?|positions?|openings?|vacanc(?:y|ies)|opportunit(?:y|ies)|"
    r"requisitions?|job-?details?|postings?)(?=/|$)",
    re.I,
)
_LOC = re.compile(r"<loc>\s*(.*?)\s*</loc>", re.I | re.S)
_ENTRY = re.compile(r"<(url|sitemap)\b.*?</\1>", re.I | re.S)
_LASTMOD = re.compile(r"<lastmod>\s*(.*?)\s*</lastmod>", re.I | re.S)


class Stopped(PostingError):
    """The site said no (HTTP 403) or "too many requests" (429): stop reading it."""


@dataclass(slots=True)
class Robots:
    allow: list[str] = field(default_factory=list)
    disallow: list[str] = field(default_factory=list)
    sitemaps: list[str] = field(default_factory=list)

    def allowed(self, path: str) -> bool:
        """The longest matching rule wins; Allow wins a tie (as Google reads robots.txt)."""
        best, ok = -1, True
        for rules, verdict in ((self.disallow, False), (self.allow, True)):
            for rule in rules:
                if _rule_matches(rule, path) and (
                    len(rule) > best or (len(rule) == best and verdict)
                ):
                    best, ok = len(rule), verdict
        return ok


def _rule_matches(rule: str, path: str) -> bool:
    if not rule:
        return False
    pattern = "".join(".*" if ch == "*" else re.escape(ch) for ch in rule.rstrip("$"))
    return bool(re.match(pattern + ("$" if rule.endswith("$") else ""), path))


def parse_robots(text: str) -> Robots:
    """The rules for user-agent * and for us (ours win when both exist), and the sitemaps."""
    groups: dict[str, Robots] = {}
    out = Robots()
    agents: list[str] = []
    in_rules = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (x.strip() for x in line.split(":", 1))
        key = key.lower()
        if key == "sitemap":
            if value:
                out.sitemaps.append(value)
            continue
        if key == "user-agent":
            if in_rules:
                agents, in_rules = [], False
            agents.append(value.lower())
            continue
        if key in ("allow", "disallow"):
            in_rules = True
            for agent in agents:
                group = groups.setdefault(agent, Robots())
                if value:  # an empty Disallow allows everything
                    (group.allow if key == "allow" else group.disallow).append(value)
    mine = next((g for a, g in groups.items() if a != "*" and a in AGENT), None)
    rules = mine or groups.get("*") or Robots()
    out.allow, out.disallow = rules.allow, rules.disallow
    return out


_LIST_QUERY = re.compile(r"^(page|p|sort|q|search|keywords?|location|offset|start)=", re.I)


def looks_like_job_page(path: str, query: str = "") -> bool:
    """/careers/backend-engineer-123 and /job-details?id=5 yes; /careers/, /jobs?page=2
    (the lists) and /blog/careers-advice no."""
    m = JOB_PATH.search(path)
    if not m:
        return False
    rest = path[m.end() :].strip("/")
    if not rest:
        return bool(query) and not _LIST_QUERY.match(query)
    return not re.fullmatch(r"(search|index(\.html?)?|all|list|page/?\d*)", rest)


def _get(fetch: Fetch, url: str) -> str | None:
    """The page, None if it isn't there (404 and the like); Stopped on 403/429."""
    try:
        return fetch(url)
    except PostingError as exc:
        if re.search(r"HTTP (403|429)\b|slow down", str(exc)):
            raise Stopped(str(exc)) from exc
        return None


def _entries(xml: str) -> tuple[list[tuple[str, str]], list[str]]:
    """(page url, lastmod) from a urlset, and nested sitemap urls from a sitemap index."""
    pages: list[tuple[str, str]] = []
    nested: list[str] = []
    for m in _ENTRY.finditer(xml):
        loc = _LOC.search(m.group(0))
        if not loc:
            continue
        url = unescape(loc.group(1)).strip()
        if m.group(1).lower() == "sitemap":
            nested.append(url)
        else:
            mod = _LASTMOD.search(m.group(0))
            pages.append((url, mod.group(1).strip() if mod else ""))
    return pages, nested


def job_urls(site: str, fetch: Fetch) -> list[str]:
    """The job pages a site's sitemaps list that robots.txt lets us read, newest first."""
    host = site.split("/", 1)[0]
    prefix = "/" + site.split("/", 1)[1] if "/" in site else ""
    root = f"https://{host}"
    text = _get(fetch, f"{root}/robots.txt")
    robots = parse_robots(text) if text else Robots()
    queue = list(dict.fromkeys(robots.sitemaps)) or [f"{root}/sitemap.xml"]
    found: dict[str, str] = {}
    read = 0
    while queue and read < SITEMAP_FILES:
        url = queue.pop(0)
        if url.lower().endswith(".gz"):
            continue  # compressed sitemaps: not read
        read += 1
        xml = _get(fetch, url)
        if not xml:
            continue
        pages, nested = _entries(xml)
        # Sitemaps about jobs first: an index can list hundreds about other things.
        nested.sort(key=lambda u: not JOB_PATH.search(urlsplit(u).path or ""))
        queue += [u for u in nested if u not in queue]
        for page, mod in pages:
            parts = urlsplit(page)
            if (parts.hostname or "").lower() != host:
                continue
            path = parts.path or "/"
            if prefix and not path.startswith(prefix):
                continue
            if looks_like_job_page(path, parts.query) and robots.allowed(path):
                found.setdefault(page, mod)
    return sorted(found, key=lambda u: found[u], reverse=True)


def read_site(
    site: str, fetch: Fetch, seen: Known | None = None, limit: int = SITE_PAGES
) -> tuple[list[Job], list[str]]:
    """(jobs read now, every job page the site lists). Pages already stored with their text
    (seen) are not read again; a 403 or 429 stops the rest."""
    urls = job_urls(site, fetch)
    todo = [u for u in urls if seen is None or not seen(u)][: max(0, limit)]
    stop = threading.Event()

    def one(url: str) -> Job | None:
        if stop.is_set():
            return None
        try:
            html = _get(fetch, url)
        except Stopped:
            stop.set()
            return None
        if not html:
            return None
        job = from_jsonld(html, url)  # only pages with a JobPosting record count
        if job is None:
            return None
        job.url = url
        job.site = "sitemap"
        job.company = job.company or site.split("/", 1)[0]
        return job

    with ThreadPoolExecutor(max_workers=AT_ONCE) as pool:
        jobs = [j for j in pool.map(one, todo) if j is not None]
    return jobs, urls


def sitemap(site: str, fetch: Fetch, seen: Known | None = None) -> list[Job]:
    return read_site(site, fetch, seen)[0]


def find_site(url: str, fetch: Fetch, tries: int = 5) -> tuple[str, str] | None:
    """(site, company name) if this careers site's sitemap lists job pages with JobPosting
    records (a few of the newest are checked), else None."""
    parts = urlsplit(url if "://" in url else f"https://{url}")
    host = (parts.hostname or "").lower()
    if not host:
        return None
    try:
        urls = job_urls(host, fetch)
    except Stopped:
        return None
    for page in urls[:tries]:
        try:
            html = _get(fetch, page)
        except Stopped:
            return None
        job = from_jsonld(html, page) if html else None
        if job is not None:
            return host, job.company or host
    return None
