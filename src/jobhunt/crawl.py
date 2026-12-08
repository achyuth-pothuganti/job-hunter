"""Find companies' job boards in Common Crawl's public index (`jobhunt companies seed`).

Common Crawl publishes which web addresses it has seen. Asking it for every address under
boards.greenhouse.io, jobs.lever.co and the other hiring systems gives thousands of company
ids (the first part of each path). They are queued in explore.db and checked a few hundred
at a time, the same way as a link in a listing: a company is added only if its job list
loads. Nothing here logs in anywhere or applies to anything.

When the index server doesn't answer, the same index is read from Common Crawl's file
server instead: cluster.idx (a sorted list of where each block of the index starts) is
searched with small byte-range requests, and only the blocks for the hiring systems'
addresses are downloaded (a few hundred KB each).
"""

from __future__ import annotations

import json
import re
import time
import zlib
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from jobhunt import discover
from jobhunt.posting import PostingError, fetch_api, fetch_range

Fetch = Callable[..., str]
Say = Callable[[str], None]
Ranges = Callable[..., tuple[bytes, int]]  # (url, *, start, end) -> (bytes, file size)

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
DATA = "https://data.commoncrawl.org"
# The same queries as index keys (SURT: the host backwards, then the path).
SURTS: dict[str, list[str]] = {
    "greenhouse": ["io,greenhouse,boards)/", "io,greenhouse,job-boards)/"],
    "lever": ["co,lever,jobs)/"],
    "ashby": ["com,ashbyhq,jobs)/"],
    "workable": ["com,workable,apply)/"],
    "smartrecruiters": ["com,smartrecruiters,jobs)/"],
    "paylocity": ["com,paylocity,recruiting)/recruiting/jobs/"],
    "cats": ["com,catsone,"],
    "workday": ["com,myworkdayjobs,"],
}
BLOCKS_PER_PAGE = 5  # an index server page is 5 blocks of about 3,000 addresses
CHUNK = 65_536  # bytes of cluster.idx per request
SCAN_LIMIT = 8_000_000  # most bytes of cluster.idx read past the start of a range
FILE_RETRIES = 3  # the file server says "slow down" (HTTP 503) when asked a lot at once
FILE_PAUSE = 5.0  # seconds before the first retry; 3 times longer each time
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
    via: str = "index"  # or "files": the index server was down; "list": a file you imported
    files: int = 0  # imported files read
    other_links: int = 0  # links in them on a system Job Hunter doesn't read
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

        if self.via == "queue":
            parts = ["The queue"]
        elif self.via == "list":
            parts = [
                f"{self.files} file(s): {self.addresses} links "
                f"({self.other_links} on systems Job Hunter doesn't read), "
                f"{sum(self.queued.values())} new company ids"
                + (f" ({per(self.queued)})" if self.queued else "")
            ]
        else:
            parts = [
                f"Common Crawl{' files' if self.via == 'files' else ''} "
                f"({', '.join(self.crawls) or 'no crawl'}): {self.addresses} addresses, "
                f"{sum(self.queued.values())} new company ids"
                + (f" ({per(self.queued)})" if self.queued else "")
            ]
        parts += [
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


# --- the same index, read from the file server -----------------------------------------


def file_crawls(fetch: Fetch) -> list[str]:
    """Every crawl the file server lists, newest first."""
    text = fetch(f"{DATA}/crawl-data/index.html")
    return sorted(set(re.findall(r"CC-MAIN-\d{4}-\d{2}", text)), reverse=True)


def _cluster(crawl: str) -> str:
    return f"{DATA}/cc-index/collections/{crawl}/indexes/cluster.idx"


def _lines_after(ranges: Ranges, url: str, pos: int) -> tuple[list[str], int]:
    """Whole lines of cluster.idx starting after byte `pos` (or at 0), and the file size."""
    data, size = ranges(url, start=pos, end=pos + CHUNK - 1)
    text = data.decode("utf-8", errors="replace")
    if pos > 0:
        text = text.split("\n", 1)[1] if "\n" in text else ""
    lines = text.split("\n")
    if pos + len(data) < size:
        lines = lines[:-1]  # cut off by the chunk
    return [x for x in lines if x], size


def _key(line: str) -> str:
    return line.split(" ", 1)[0]


def blocks_for(ranges: Ranges, crawl: str, prefix: str) -> list[tuple[str, int, int]]:
    """The index blocks (file, offset, length) that can hold addresses starting `prefix`:
    found by a binary search over cluster.idx, a few dozen small requests."""
    url = _cluster(crawl)
    _, size = _lines_after(ranges, url, 0)
    lo, hi = 0, size
    while hi - lo > CHUNK:
        mid = (lo + hi) // 2
        got, _ = _lines_after(ranges, url, mid)
        if got and _key(got[0]) < prefix:
            lo = mid
        else:
            hi = mid
    out: list[tuple[str, int, int]] = []
    before: tuple[str, int, int] | None = None
    pos, read = lo, 0
    while pos < size and read < SCAN_LIMIT:
        data, size = ranges(url, start=pos, end=pos + CHUNK - 1)
        if not data:
            break
        last = pos + len(data) >= size
        cut = len(data) if last else data.rfind(b"\n") + 1
        if cut <= 0:
            break  # a line longer than a chunk: not cluster.idx
        rows = data[:cut].decode("utf-8", errors="replace").split("\n")
        if pos == lo and lo > 0:
            rows = rows[1:]  # the first line was cut at `lo`
        done = False
        for row in rows:
            parts = row.split("\t")
            if len(parts) < 4:
                continue
            key = _key(parts[0])
            block = (parts[1], int(parts[2]), int(parts[3]))
            if key < prefix:
                before = block  # may hold the first matching addresses
            elif key.startswith(prefix):
                if before and not out:
                    out.append(before)
                out.append(block)
            else:
                if before and not out:
                    out.append(before)  # all of them fit in that one block
                done = True
                break
        if done:
            break
        pos += cut
        read += cut
    return out


def spread(blocks: list[Any], n: int, week: int) -> list[Any]:
    """n of the blocks, spread over the whole range (a different spread each week)."""
    if len(blocks) <= n:
        return blocks
    step = len(blocks) / n
    shift = week % max(1, int(step))
    return [blocks[min(len(blocks) - 1, int(i * step) + shift)] for i in range(n)]


def block_urls(ranges: Ranges, crawl: str, block: tuple[str, int, int], prefix: str) -> list[str]:
    name, offset, length = block
    url = f"{DATA}/cc-index/collections/{crawl}/indexes/{name}"
    data, _ = ranges(url, start=offset, end=offset + length - 1)
    try:
        text = zlib.decompress(data, 16 + zlib.MAX_WBITS).decode("utf-8", errors="replace")
    except zlib.error as exc:
        raise PostingError(f"index block {name}@{offset} didn't unpack") from exc
    out = []
    for line in text.splitlines():
        if not line.startswith(prefix):
            continue
        try:
            got = json.loads(line.split(" ", 2)[2]).get("url")
        except (ValueError, IndexError, AttributeError):
            continue
        if got:
            out.append(str(got))
    return out


def patient(ranges: Ranges, pause: float | None = None) -> Ranges:
    """ranges, waiting and trying again when the file server says "slow down" (HTTP 503 or
    429), and pausing briefly between requests so it doesn't have to."""
    wait = FILE_PAUSE if pause is None else pause

    def get(url: str, *, start: int, end: int) -> tuple[bytes, int]:
        for attempt in range(FILE_RETRIES + 1):
            try:
                got = ranges(url, start=start, end=end)
            except PostingError as exc:
                busy = "HTTP 503" in str(exc) or "HTTP 429" in str(exc)
                if not busy or attempt == FILE_RETRIES:
                    raise
                time.sleep(wait * 3**attempt)
                continue
            time.sleep(wait / 50)
            return got
        raise AssertionError("unreachable")

    return get


def collect_files(
    store: Any,
    fetch: Fetch,
    ranges: Ranges,
    report: SeedReport,
    *,
    crawls: int = CRAWLS,
    pages: int = PAGES,
    portals: list[str] | None = None,
    say: Say = lambda _m: None,
    week: int | None = None,
) -> None:
    """collect(), reading the index files directly (the index server is down)."""
    report.via = "files"
    ranges = patient(ranges)
    week = date.today().isocalendar().week if week is None else week
    for crawl in file_crawls(fetch):
        if len(report.crawls) >= max(1, crawls):
            break
        try:
            ranges(_cluster(crawl), start=0, end=0)
        except PostingError:  # this crawl's index isn't published yet
            continue
        report.crawls.append(crawl)
        for portal in portals or list(SURTS):
            for prefix in SURTS[portal]:
                try:
                    blocks = blocks_for(ranges, crawl, prefix)
                except (PostingError, ValueError) as exc:
                    report.errors.append(f"{crawl} {prefix}: {exc}")
                    continue
                chosen = spread(blocks, max(0, pages) * BLOCKS_PER_PAGE, week)
                for n, block in enumerate(chosen, 1):
                    say(f"Common Crawl files {crawl}: {portal} block {n} of {len(chosen)}...")
                    try:
                        urls = block_urls(ranges, crawl, block, prefix)
                    except PostingError as exc:
                        report.errors.append(f"{crawl} {prefix}: {exc}")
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
    via: str = "crawl",
    skip: set[tuple[str, str]] | None = None,
) -> None:
    """Check up to `limit` queued ids: a company is added only if its job list loads. Ids
    whose site didn't answer clearly stay queued; they are added to `skip` (when given) so
    a longer run doesn't ask for them again."""
    skip = skip if skip is not None else set()
    todo = [t for t in store.pending_seeds(limit + len(skip)) if t not in skip][: max(0, limit)]
    if todo:
        say(f"Checking {len(todo)} company job boards (8 at a time)...")

    def one(item: tuple[str, str]) -> discover.Found | discover.Unsure | None:
        try:
            return discover.find_by_link(item[0], item[1], fetch, via=via)
        except discover.Unsure as exc:
            return exc
        except (PostingError, ValueError, KeyError) as exc:
            return discover.Unsure(str(exc))

    day = date.today().isoformat()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for (portal, slug), got in zip(todo, pool.map(one, todo), strict=True):
            if isinstance(got, discover.Unsure):
                report.unsure += 1
                skip.add((portal, slug))
                continue
            report.checked += 1
            store.seed_checked(portal, slug, day)
            store.record_probe(f"link {portal}:{slug}", "found" if got else "miss", day)
            if got and store.watch(got.portal, got.slug, got.name, got.via, day):
                report.found[portal] += 1
    report.waiting = store.pending_seeds_count()


COOL_DOWN = 60.0  # seconds to wait when most of a batch was refused ("too many requests")
COOL_DOWNS = 5  # in a row, then the rest is left queued for later


def verify_queue(
    store: Any,
    make_fetch: Callable[[], Fetch],
    report: SeedReport,
    *,
    batch: int = 200,
    limit: int | None = None,
    say: Say = lambda _m: None,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Check the whole queue (or `limit` ids), `batch` at a time, saying how it goes. Each
    id is marked as it is checked, so stopping and running it again carries on. Every batch
    gets a fresh polite fetcher (make_fetch). When most of a batch didn't answer clearly
    (a site said "too many requests"), it waits COOL_DOWN seconds and tries those again;
    after COOL_DOWNS such batches in a row it stops, and the rest stays queued."""
    skip: set[tuple[str, str]] = set()
    report.via = "queue"
    cools = 0
    while limit is None or report.checked + report.unsure < limit:
        room = batch if limit is None else min(batch, limit - report.checked - report.unsure)
        before, unsure_before, skipped = report.checked, report.unsure, set(skip)
        verify(store, make_fetch(), report, limit=room, skip=skip)
        tried = report.checked - before + report.unsure - unsure_before
        if not tried:
            break  # nothing left to try
        refused = report.unsure - unsure_before
        if refused * 2 > tried:
            cools += 1
            report.unsure = unsure_before  # not counted: they are tried again
            skip = skipped
            if cools > COOL_DOWNS:
                say(f"Sites keep saying \u201ctoo many requests\u201d: stopping; "
                    f"{report.waiting:,} stay queued for later.")  # fmt: skip
                break
            say(f"Most of the last batch was refused; waiting {COOL_DOWN:.0f} s "
                f"({cools} of {COOL_DOWNS})...")  # fmt: skip
            sleep(COOL_DOWN)
            continue
        cools = 0
        say(
            f"{report.checked:,} checked, {sum(report.found.values()):,} companies added, "
            f"{report.unsure:,} didn't answer clearly (kept for later), "
            f"{report.waiting:,} still queued"
        )


def seed(
    store: Any,
    *,
    fetch: Fetch | None = None,
    crawls: int = CRAWLS,
    pages: int = PAGES,
    check: int = VERIFY,
    portals: list[str] | None = None,
    say: Say = lambda _m: None,
    ranges: Ranges | None = None,
) -> SeedReport:
    """Look in Common Crawl for new company job boards, then check some of them. If the
    index server doesn't answer, read the index files instead (with `ranges`; by default
    only when `fetch` isn't given, so tests with a fake fetch never reach the network)."""
    gentle = discover.polite(fetch or fetch_index)
    if ranges is None and fetch is None:
        ranges = fetch_range
    report = SeedReport()
    try:
        collect(store, gentle, report, crawls=crawls, pages=pages, portals=portals, say=say)
    except (PostingError, ValueError, KeyError) as exc:
        if ranges is None or report.crawls:
            report.errors.append(f"Common Crawl index: {exc}")
        else:
            say(f"Common Crawl's index server didn't answer ({exc}); reading its files...")
            try:
                collect_files(
                    store, gentle, ranges, report,
                    crawls=crawls, pages=pages, portals=portals, say=say,
                )  # fmt: skip
            except (PostingError, ValueError, KeyError) as err:
                report.errors.append(f"Common Crawl files: {err}")
    verify(store, discover.polite(fetch or fetch_api), report, limit=check, say=say)
    store.set_meta("last_seed", datetime.now().isoformat(timespec="seconds"))
    return report


def seed_due(store: Any, today: date | None = None) -> bool:
    last = store.get_meta("last_seed")
    if not last:
        return True
    day = today or date.today()
    return date.fromisoformat(last[:10]) <= day - timedelta(days=SEED_EVERY_DAYS)


# --- a list of career pages you downloaded (`jobhunt companies import`) ------------------

IMPORT_SUFFIXES = (".ndjson", ".jsonl", ".json", ".yml", ".yaml", ".txt", ".csv", ".tsv", ".md")
IMPORT_MAX_BYTES = 100_000_000
_LINK = re.compile(r"https?://[^\s\"'<>`|\\]+")


def _import_files(path: Path) -> list[Path]:
    if path.is_dir():
        return sorted(p for p in path.rglob("*") if p.is_file() and p.suffix in IMPORT_SUFFIXES)
    if not path.is_file():
        raise ValueError(f"No such file or folder: {path}")
    return [path]


def ids_in_text(text: str) -> tuple[set[tuple[str, str]], int, int]:
    """(company ids, links, links on other systems) in a file of any kind: one row or
    line at a time, skipping rows marked "retired": true (career-ops' employer registry)."""
    ids: set[tuple[str, str]] = set()
    links = other = 0
    for line in text.splitlines():
        if '"retired"' in line:
            try:
                if json.loads(line).get("retired") is True:
                    continue
            except (ValueError, AttributeError):
                pass
        for url in _LINK.findall(line):
            links += 1
            got = discover.parse_ats_url(url.rstrip(".,;:)]}"))
            if got:
                ids.add(got)
            else:
                other += 1
    return ids, links, other


def import_list(
    store: Any,
    path: Path,
    *,
    fetch: Fetch | None = None,
    check: int = VERIFY,
    say: Say = lambda _m: None,
) -> SeedReport:
    """Company job boards from a file (or a folder of them) you downloaded, such as
    career-ops' employer registry: queued like Common Crawl's, then up to `check` of them
    checked now (the rest on later refreshes). Nothing from the file is kept but the ids."""
    report = SeedReport(via="list")
    files = _import_files(Path(path).expanduser())
    total = 0
    ids: set[tuple[str, str]] = set()
    for file in files:
        total += file.stat().st_size
        if total > IMPORT_MAX_BYTES:
            raise ValueError(f"More than {IMPORT_MAX_BYTES // 1_000_000} MB: import less at once.")
        found, links, other = ids_in_text(file.read_text(errors="replace"))
        ids |= found
        report.files += 1
        report.addresses += links
        report.other_links += other
    for portal in sorted({p for p, _ in ids}):
        report.queued[portal] += store.queue_seeds(sorted(i for i in ids if i[0] == portal))
    say(f"{len(ids)} company job boards in {report.files} file(s); checking new ones...")
    verify(store, discover.polite(fetch or fetch_api), report, limit=check, say=say, via="list")
    return report
