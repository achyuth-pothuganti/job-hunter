"""Find companies' job boards in Common Crawl's public index (`jobhunt companies seed`).

Common Crawl publishes which web addresses it has seen. Asking it for every address under
boards.greenhouse.io, jobs.lever.co and the other hiring systems gives thousands of company
ids (the first part of each path). They are queued in explore.db and checked a few hundred
at a time, the same way as a link in a listing: a company is added only if its job list
loads. Nothing here logs in anywhere or applies to anything.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

from jobhunt import discover
from jobhunt.posting import PostingError, fetch_api

Fetch = Callable[..., str]
Say = Callable[[str], None]

INDEX = "https://index.commoncrawl.org"
# What to ask the index for, per hiring system. "*.host" means every subdomain.
QUERIES: dict[str, list[str]] = {
    "greenhouse": ["boards.greenhouse.io/*", "job-boards.greenhouse.io/*"],
    "lever": ["jobs.lever.co/*"],
    "ashby": ["jobs.ashbyhq.com/*"],
    "workable": ["apply.workable.com/*"],
    "smartrecruiters": ["jobs.smartrecruiters.com/*"],
    "paylocity": ["recruiting.paylocity.com/recruiting/jobs/*"],
    "cats": ["*.catsone.com"],
    "workday": ["*.myworkdayjobs.com"],
}
CRAWLS = 2  # newest crawls to look in
PAGES = 2  # index pages per query and crawl (each holds up to ~15,000 addresses)
VERIFY = 200  # new company ids checked per run
SEED_EVERY_DAYS = 7


def fetch_index(url: str, **kw: Any) -> str:
    return fetch_api(url, timeout=90, **kw)  # the index is slow on big queries


def newest_crawls(fetch: Fetch, n: int = CRAWLS) -> list[str]:
    data = json.loads(fetch(f"{INDEX}/collinfo.json"))
    return [str(c["id"]) for c in data[: max(1, n)] if c.get("id")]


def _query(crawl: str, pattern: str, **extra: Any) -> str:
    return f"{INDEX}/{crawl}-index?" + urlencode(
        {"url": pattern, "output": "json", "fl": "url", **extra}
    )


def page_count(fetch: Fetch, crawl: str, pattern: str) -> int:
    try:
        body = fetch(_query(crawl, pattern, showNumPages="true"))
    except PostingError as exc:
        if "HTTP 404" in str(exc):  # nothing captured for this address
            return 0
        raise
    try:
        return int(json.loads(body.splitlines()[0]).get("pages") or 0)
    except (ValueError, IndexError, AttributeError):
        return 0


def page_urls(fetch: Fetch, crawl: str, pattern: str, page: int) -> list[str]:
    try:
        body = fetch(_query(crawl, pattern, page=page))
    except PostingError as exc:
        if "HTTP 404" in str(exc):
            return []
        raise
    out = []
    for line in body.splitlines():
        try:
            url = json.loads(line).get("url")
        except (ValueError, AttributeError):
            continue
        if url:
            out.append(str(url))
    return out


@dataclass(slots=True)
class SeedReport:
    crawls: list[str] = field(default_factory=list)
    addresses: int = 0
    queued: Counter[str] = field(default_factory=Counter)  # new ids per portal
    checked: int = 0
    found: Counter[str] = field(default_factory=Counter)  # companies added per portal
    unsure: int = 0
    waiting: int = 0  # still queued for later runs
    errors: list[str] = field(default_factory=list)

    def text(self) -> str:
        def per(c: Counter[str]) -> str:
            return ", ".join(f"{discover.PORTAL_NAMES.get(p, p)} {n}" for p, n in c.most_common())

        parts = [
            f"Common Crawl ({', '.join(self.crawls) or 'no crawl'}): {self.addresses} addresses, "
            f"{sum(self.queued.values())} new company ids"
            + (f" ({per(self.queued)})" if self.queued else ""),
            f"checked {self.checked}, added {sum(self.found.values())}"
            + (f" ({per(self.found)})" if self.found else ""),
        ]
        if self.waiting:
            parts.append(f"{self.waiting} still to check on later runs")
        if self.unsure:
            parts.append(f"{self.unsure} didn't answer clearly (tried again later)")
        return "; ".join(parts) + "."


def collect(
    store: Any,
    fetch: Fetch,
    report: SeedReport,
    *,
    crawls: int = CRAWLS,
    pages: int = PAGES,
    portals: list[str] | None = None,
    say: Say = lambda _m: None,
) -> None:
    """Queue every new company id the index knows, page by page (at most `pages` each)."""
    report.crawls = newest_crawls(fetch, crawls)
    for crawl in report.crawls:
        for portal in portals or list(QUERIES):
            for pattern in QUERIES[portal]:
                try:
                    total = page_count(fetch, crawl, pattern)
                except PostingError as exc:
                    report.errors.append(f"{crawl} {pattern}: {exc}")
                    continue
                for page in range(min(total, max(0, pages))):
                    say(f"Common Crawl {crawl}: {pattern} page {page + 1} of {total}...")
                    try:
                        urls = page_urls(fetch, crawl, pattern, page)
                    except PostingError as exc:
                        report.errors.append(f"{crawl} {pattern} page {page}: {exc}")
                        break
                    report.addresses += len(urls)
                    ids = {discover.parse_ats_url(u) for u in urls} - {None}
                    new = store.queue_seeds(sorted(i for i in ids if i and i[0] == portal))
                    report.queued[portal] += new


def verify(
    store: Any,
    fetch: Fetch,
    report: SeedReport,
    *,
    limit: int = VERIFY,
    workers: int = discover.AT_ONCE,
    say: Say = lambda _m: None,
) -> None:
    """Check up to `limit` queued ids: a company is added only if its job list loads."""
    todo = store.pending_seeds(limit)
    if todo:
        say(f"Checking {len(todo)} company job boards (8 at a time)...")

    def one(item: tuple[str, str]) -> discover.Found | discover.Unsure | None:
        try:
            return discover.find_by_link(item[0], item[1], fetch, via="crawl")
        except discover.Unsure as exc:
            return exc
        except (PostingError, ValueError, KeyError) as exc:
            return discover.Unsure(str(exc))

    day = date.today().isoformat()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for (portal, slug), got in zip(todo, pool.map(one, todo), strict=True):
            if isinstance(got, discover.Unsure):
                report.unsure += 1
                continue
            report.checked += 1
            store.seed_checked(portal, slug, day)
            store.record_probe(f"link {portal}:{slug}", "found" if got else "miss", day)
            if got and store.watch(got.portal, got.slug, got.name, got.via, day):
                report.found[portal] += 1
    report.waiting = store.pending_seeds_count()


def seed(
    store: Any,
    *,
    fetch: Fetch | None = None,
    crawls: int = CRAWLS,
    pages: int = PAGES,
    check: int = VERIFY,
    portals: list[str] | None = None,
    say: Say = lambda _m: None,
) -> SeedReport:
    """Look in Common Crawl for new company job boards, then check some of them."""
    gentle = discover.polite(fetch or fetch_index)
    report = SeedReport()
    try:
        collect(store, gentle, report, crawls=crawls, pages=pages, portals=portals, say=say)
    except (PostingError, ValueError, KeyError) as exc:
        report.errors.append(f"Common Crawl index: {exc}")
    verify(store, discover.polite(fetch or fetch_api), report, limit=check, say=say)
    store.set_meta("last_seed", datetime.now().isoformat(timespec="seconds"))
    return report


def seed_due(store: Any, today: date | None = None) -> bool:
    last = store.get_meta("last_seed")
    if not last:
        return True
    day = today or date.today()
    return date.fromisoformat(last[:10]) <= day - timedelta(days=SEED_EVERY_DAYS)
