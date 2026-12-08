"""Career-page discovery: which companies post their jobs on Greenhouse, Lever, Ashby,
Workable or SmartRecruiters, so Explore can read each one's whole job board.

Two ways to find one:
  * links: a listing (or a job on your board) that points at a hiring system's page,
    e.g. https://boards.greenhouse.io/acme/jobs/123 means the board "greenhouse:acme";
  * names: a company seen in Explore or on your board is tried under a few likely board
    names (acmedata, acme-data, without Inc/LLC/Corp) on all five systems.

A guessed board counts only if it is really that company: Greenhouse, Workable and
SmartRecruiters say the company's name, which must match; Lever and Ashby don't, so the
company's name must appear in one of the board's postings. Nothing here applies to
anything: it only decides which public job lists Explore reads.
"""

from __future__ import annotations

import html
import json
import re
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from jobhunt import sources
from jobhunt.posting import PostingError

Fetch = Callable[[str], str]

# Systems whose board name can be guessed from a company's name. (Paylocity, CATS and
# Workday ids can't be guessed: they come from real links only.)
SLUG_PORTALS = ("greenhouse", "lever", "ashby", "workable", "smartrecruiters")
NAMES_PER_REFRESH = 60
LINKS_PER_REFRESH = 60
AT_ONCE = 8
FORGET_MISSES_DAYS = 30
PORTAL_NAMES = {
    "greenhouse": "Greenhouse",
    "lever": "Lever",
    "ashby": "Ashby",
    "workable": "Workable",
    "smartrecruiters": "SmartRecruiters",
    "paylocity": "Paylocity",
    "cats": "CATS",
    "workday": "Workday",
    "sitemap": "careers site",
}

# --- being polite to the hiring systems ----------------------------------------------

PER_HOST = {"workable.com": 1}  # Workable answers 429 quickly; the others take a few at once
DEFAULT_PER_HOST = 4
MIN_GAP = {"workable.com": 1.0}  # seconds between two requests to the same system
RETRY_PAUSE = 3.0  # seconds before asking again after a 429, 5xx or timeout (then 3x longer)
RETRIES = 2


def worth_retrying(exc: Exception) -> bool:
    """A timeout, a server error (HTTP 5xx) or "too many requests" (429) may pass; anything
    else won't: a 404 means not found, a 403 means not allowed, and a name that doesn't
    resolve won't start to."""
    text = str(exc)
    return bool(re.search(r"HTTP (429|5\d\d)\b|Timeout\b", text))


def polite(fetch: Fetch) -> Fetch:
    """fetch, but with at most a few requests to each hiring system at once, and up to
    RETRIES more tries, each after a longer pause, when a request timed out, the server
    failed (HTTP 5xx) or said "too many requests" (HTTP 429); never after a 404. A site that
    still says "too many requests" is left alone for the rest of this round (make a new
    one for the next)."""
    gates: dict[str, threading.Semaphore] = {}
    resting: set[str] = set()
    last: dict[str, float] = {}
    lock = threading.Lock()

    def site(url: str) -> str:
        host = urlsplit(url).hostname or ""
        return next((h for h in PER_HOST if host.endswith(h)), host)

    def get(url: str, **kw: Any) -> str:
        key = site(url)
        with lock:
            if key not in gates:
                gates[key] = threading.Semaphore(PER_HOST.get(key, DEFAULT_PER_HOST))
            gate = gates[key]
        with gate:
            for attempt in range(1, RETRIES + 2):
                if key in resting:
                    raise PostingError(f"{key} asked us to slow down (HTTP 429)")
                gap = MIN_GAP.get(key, 0.0)
                if gap:  # one request at a time for these (PER_HOST), so no race here
                    wait = last.get(key, 0.0) + gap - time.monotonic()
                    if wait > 0:
                        time.sleep(wait)
                    last[key] = time.monotonic()
                try:
                    return fetch(url, **kw)
                except PostingError as exc:
                    if not worth_retrying(exc):
                        raise
                    if attempt > RETRIES:
                        if "HTTP 429" in str(exc):
                            resting.add(key)
                        raise
                time.sleep(RETRY_PAUSE * 3 ** (attempt - 1))  # 3 s, then 9 s
        raise AssertionError("unreachable")

    return get


# --- links -----------------------------------------------------------------------------

ATS_HOSTS = (
    "greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "smartrecruiters.com",
    "paylocity.com", "catsone.com", "myworkdayjobs.com",
)  # fmt: skip
URL_IN_TEXT = re.compile(
    r"(?:https?://)?(?:[\w-]+\.)+(?:greenhouse\.io|lever\.co|ashbyhq\.com|workable\.com|"
    r"smartrecruiters\.com|paylocity\.com|catsone\.com|myworkdayjobs\.com)"
    r"(?::\d+)?(?:/[^\s\"'<>)\]\\]*)?",
    re.I,
)
NOT_BOARDS = {
    "embed", "api", "j", "v1", "www", "apply", "jobs", "careers", "oneclick-ui", "static",
    "assets", "js", "css", "privacy", "search", "help", "resources", "blog", "sitemap",
    "wday", "en-us", "login", "robots.txt", "favicon.ico", "sitemap.xml", "jobs.json",
}  # fmt: skip
SLUG = re.compile(r"[a-z0-9_.-]{2,80}")
GUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
LOCALE = re.compile(r"^[a-z]{2}(-[a-z]{2})?$", re.I)


def _slug(text: str) -> str | None:
    slug = unquote(text).lower().replace(" ", "-").strip(".-")
    return slug if slug not in NOT_BOARDS and SLUG.fullmatch(slug) else None


def parse_ats_url(url: str) -> tuple[str, str] | None:
    """(portal, company id) for a link to a company's job board or one of its postings, on
    any of the hiring systems Job Hunter reads, or None.

        boards.greenhouse.io/acme/jobs/1, job-boards.greenhouse.io/acme -> greenhouse, acme
        jobs.lever.co/acme/123 -> lever, acme
        jobs.ashbyhq.com/acme -> ashby, acme
        apply.workable.com/acme/j/ABC, acme.workable.com -> workable, acme
        jobs.smartrecruiters.com/Acme/744 -> smartrecruiters, acme
        recruiting.paylocity.com/recruiting/jobs/All/{guid} -> paylocity, {guid}
        devselect.catsone.com/careers/25605/jobs/1 -> cats, devselect/25605
        nvidia.wd5.myworkdayjobs.com/en-US/Site/job/x -> workday, nvidia/wd5/site
    """
    text = (url or "").strip()
    if not re.match(r"https?://", text, re.I):
        text = f"https://{text}"
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    path = [p for p in parts.path.split("/") if p]
    query = parse_qs(parts.query)
    first = _slug(path[0]) if path else None
    if host in ("boards.greenhouse.io", "job-boards.greenhouse.io"):
        if path[:1] == ["embed"] and query.get("for"):
            slug = _slug(query["for"][0])
            return ("greenhouse", slug) if slug else None
        return ("greenhouse", first) if first else None
    if host == "boards-api.greenhouse.io" and path[:2] == ["v1", "boards"] and len(path) > 2:
        slug = _slug(path[2])
        return ("greenhouse", slug) if slug else None
    if host == "jobs.lever.co":
        return ("lever", first) if first else None
    if host == "jobs.ashbyhq.com":
        return ("ashby", first) if first else None
    if host == "apply.workable.com":
        return ("workable", first) if first else None
    if host.endswith(".workable.com") and host.count(".") == 2:
        slug = _slug(host.split(".")[0])
        return ("workable", slug) if slug else None
    if host in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com"):
        return ("smartrecruiters", first) if first else None
    if host == "recruiting.paylocity.com":
        m = GUID.search(parts.path)
        return ("paylocity", m.group(0).lower()) if m else None
    if host.endswith(".catsone.com"):
        sub = host.split(".")[0]
        if len(path) >= 2 and path[0] == "careers" and path[1].isdigit() and _slug(sub):
            return "cats", f"{sub}/{path[1]}"
        return None
    m = re.fullmatch(r"([a-z0-9_-]+)\.(wd\d+)\.myworkdayjobs\.com", host)
    if m:
        rest = path[1:] if path and LOCALE.match(path[0]) else path
        if path[:2] == ["wday", "cxs"] and len(path) >= 4:
            rest = path[3:]
        site = unquote(rest[0]).lower() if rest else ""
        files = (".txt", ".xml", ".ico", ".json", ".js", ".css", ".png", ".html")
        if not SLUG.fullmatch(site) or site in ("wday", "job", "login") or site.endswith(files):
            return None  # Workday site names are often plain words like "Careers"
        return "workday", f"{m.group(1)}/{m.group(2)}/{site}"
    return None


def links_in(text: str) -> list[tuple[str, str]]:
    """(portal, company id) for every hiring-system job board the text links to."""
    out: dict[tuple[str, str], None] = {}
    for m in URL_IN_TEXT.finditer(html.unescape(text or "")):
        found = parse_ats_url(m.group(0).rstrip(".,;:"))
        if found:
            out[found] = None
    return list(out)


# --- names -----------------------------------------------------------------------------

SUFFIXES = {
    "inc", "incorporated", "llc", "llp", "lp", "corp", "corporation", "co", "ltd", "limited",
    "company", "plc", "gmbh", "ag", "sa", "pbc",
}  # fmt: skip
DESCRIPTORS = {
    "technologies", "technology", "tech", "labs", "lab", "software", "systems", "group",
    "holdings", "solutions", "services", "global", "international", "hq", "ai", "io", "app",
    "usa", "us", "america", "inc",
}  # fmt: skip
GENERIC = {
    "cloud", "digital", "smart", "global", "first", "united", "general", "american",
    "national", "health", "media", "energy", "capital", "partners", "network", "data",
}  # fmt: skip
NOT_COMPANIES = {
    "confidential", "unknown", "stealth", "anonymous", "private", "na", "none", "remote",
    "hiring", "company", "client", "ourclient", "confidentialcompany", "stealthstartup",
}  # fmt: skip


def name_words(name: str) -> list[str]:
    """The words of a company's name, without Inc/LLC/Corp and the like."""
    text = re.sub(r"\(.*?\)", " ", name.lower()).replace("&", " ").replace("'", "")
    words = re.findall(r"[a-z0-9]+", text)
    while words and words[-1] in SUFFIXES:
        words.pop()
    if words and words[0] == "the" and len(words) > 1:
        words.pop(0)
    return words


def name_key(name: str) -> str:
    """One form of a name for comparing: 'Acme Data, Inc.' and 'AcmeData' are the same."""
    return "".join(name_words(name))


def core_words(name: str) -> list[str]:
    """The name without trailing words like Technologies, Labs or Group, when what is left
    is still long enough to mean something ('Palantir Technologies' -> palantir)."""
    words = name_words(name)
    core = list(words)
    while len(core) > 1 and core[-1] in DESCRIPTORS:
        core.pop()
    key = "".join(core)
    return core if len(key) >= 5 and key not in GENERIC else words


def worth_trying(name: str) -> bool:
    key = name_key(name)
    return len(key) >= 3 and key not in NOT_COMPANIES and not key.isdigit()


def slug_guesses(name: str) -> list[str]:
    """Likely board names: acmedata, acme-data, then without words like Labs or Group, then
    with the Inc/LLC/Corp."""
    short = name_words(name)
    full = re.findall(r"[a-z0-9]+", re.sub(r"\(.*?\)", " ", name.lower()).replace("'", ""))
    out: dict[str, None] = {}
    for words in (short, core_words(name), full):
        for joined in ("".join(words), "-".join(words)):
            if SLUG.fullmatch(joined):
                out[joined] = None
    return list(out)


def same_company(a: str, b: str) -> bool:
    """'Acme Data, Inc.' is 'AcmeData'; 'Palantir Technologies' is 'Palantir'."""
    ka = name_key(a)
    if not ka:
        return False
    return ka == name_key(b) or "".join(core_words(a)) == "".join(core_words(b))


def named_in(name: str, texts: Iterable[str]) -> bool:
    """Does any text mention the company (its full name, or its core name)?"""
    forms = {tuple(name_words(name)), tuple(core_words(name))} - {()}
    for words in forms:
        pattern = re.compile(
            r"(?<![a-z0-9])" + r"[\s.,&'-]*".join(map(re.escape, words)) + r"(?![a-z0-9])", re.I
        )
        if any(pattern.search(t or "") for t in texts):
            return True
    return False


# --- checking one board ----------------------------------------------------------------


class Unsure(Exception):
    """The site didn't answer clearly (rate limit, network trouble): try another day."""


def _get(fetch: Fetch, url: str) -> Any:
    """The JSON at url, or None when there's no such board."""
    try:
        body = fetch(url)
    except PostingError as exc:
        if re.search(r"HTTP (404|410)\b", str(exc)):
            return None
        raise Unsure(str(exc)) from exc
    try:
        return json.loads(body)
    except ValueError as exc:  # cut short or an error page: not a clear "no"
        raise Unsure("the answer wasn't readable") from exc


def _get_text(fetch: Fetch, url: str, **kw: Any) -> str | None:
    """The page at url, or None when it isn't there (404)."""
    try:
        return fetch(url, **kw)
    except PostingError as exc:
        if re.search(r"HTTP (404|410|422)\b", str(exc)):
            return None
        raise Unsure(str(exc)) from exc


def _texts(postings: list[Any], *keys: str) -> list[str]:
    return [
        " ".join(str(p.get(k) or "") for k in keys) for p in postings[:5] if isinstance(p, dict)
    ]


def board(portal: str, slug: str, fetch: Fetch) -> tuple[str, list[str]] | None:
    """(the company's name as the board gives it, or '', a few postings' text), or None when
    the board doesn't exist."""
    if portal == "greenhouse":
        data = _get(fetch, f"https://boards-api.greenhouse.io/v1/boards/{slug}")
        return (str(data.get("name") or ""), []) if isinstance(data, dict) else None
    if portal == "workable":
        data = _get(fetch, f"https://apply.workable.com/api/v1/widget/accounts/{slug}")
        return (str(data.get("name") or ""), []) if isinstance(data, dict) else None
    if portal == "smartrecruiters":
        data = _get(fetch, f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1")
        content = (data or {}).get("content") if isinstance(data, dict) else None
        if not content:  # unknown names answer 200 with nothing in them
            return None
        return str((content[0].get("company") or {}).get("name") or ""), []
    if portal == "lever":
        data = _get(fetch, f"https://api.lever.co/v0/postings/{slug}?mode=json&limit=5")
        if not isinstance(data, list):
            return None
        return "", _texts(data, "text", "descriptionPlain", "additionalPlain")
    if portal == "ashby":
        data = _get(fetch, f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
        if not isinstance(data, dict):
            return None
        jobs = [j for j in data.get("jobs") or [] if j.get("isListed") is not False]
        return "", _texts(jobs, "title", "descriptionPlain")
    if portal == "paylocity":
        page = _get_text(fetch, f"https://recruiting.paylocity.com/recruiting/jobs/All/{slug}")
        if page is None or "window.pageData" not in page:
            return None
        return str(sources._page_data(page).get("ModuleTitle") or ""), []
    if portal == "cats":
        sub, portal_id = slug.split("/", 1)
        page = _get_text(fetch, f"https://{sub}.catsone.com/careers/{portal_id}/jobs")
        if page is None or f"/careers/{portal_id}" not in page:
            return None
        m = re.search(r"<title>[^<|]*\|\s*([^<]+)</title>", page)
        return (html.unescape(m.group(1)).strip() if m else ""), []
    if portal == "workday":
        tenant, wd, site = slug.split("/", 2)
        body = {"limit": 1, "offset": 0, "searchText": "", "appliedFacets": {}}
        url = f"https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs"
        page = _get_text(fetch, url, data=body)
        try:
            data = json.loads(page) if page is not None else None
        except ValueError:
            data = None  # Workday answers a wrong site name with a web page, not JSON
        if not isinstance(data, dict) or "jobPostings" not in data:
            return None
        return tenant.replace("-", " ").title(), []
    raise ValueError(f"unknown portal {portal}")


def check(portal: str, slug: str, fetch: Fetch, company: str | None = None) -> str | None:
    """The company's name if portal:slug is a live board (of that company, if one is given)."""
    got = board(portal, slug, fetch)
    if got is None:
        return None
    name, texts = got
    if company is None:  # a link someone published: the board is enough
        return name or slug.replace("-", " ").title()
    if name:
        return name if same_company(name, company) else None
    return company if named_in(company, texts) else None


@dataclass(slots=True)
class Found:
    portal: str
    slug: str
    name: str
    via: str  # "link", "name", "you", "crawl" (Common Crawl) or "list" (an imported file)

    @property
    def entry(self) -> str:
        return f"{self.portal}:{self.slug}"

    def label(self) -> str:
        return f"{self.name} ({PORTAL_NAMES[self.portal]})"


def find_by_name(name: str, fetch: Fetch, via: str = "name") -> Found | None:
    """Try the likely board names on every system. Raises Unsure when a site didn't answer
    clearly and nothing was found elsewhere."""
    unsure: Unsure | None = None
    for slug in slug_guesses(name):
        for portal in SLUG_PORTALS:
            try:
                got = check(portal, slug, fetch, name)
            except Unsure as exc:
                unsure = exc
                continue
            if got:
                return Found(portal, slug, got, via)
    if unsure:
        raise unsure
    return None


def find_by_link(
    portal: str, slug: str, fetch: Fetch, hint: str = "", via: str = "link"
) -> Found | None:
    """The board a link points at, if it's there and (for a link found with a listing) it
    is that listing's company: the board's own name must match. Lever and Ashby give no
    name, so the listing's company name is used."""
    got = check(portal, slug, fetch)
    if got is None:
        return None
    named = portal not in ("lever", "ashby")
    if hint and via == "link" and named and not same_company(got, hint):
        return None
    if not named and hint:
        got = hint
    return Found(portal, slug, got, via)


LOOKS_LIKE_LINK = re.compile(r"^(https?://)?[\w-]+(\.[\w-]+)+(/\S*)?$", re.I)


def find_from_text(text: str, fetch: Fetch) -> list[Found]:
    """What you typed in the board: a job-board link, a company's own careers page (which
    usually links to its job board), or a company name."""
    text = " ".join((text or "").split())
    if not text:
        raise ValueError("Paste a careers link or type a company name.")
    if not LOOKS_LIKE_LINK.match(text):
        if not worth_trying(text):
            raise ValueError("That name is too short or too generic to look for.")
        found = find_by_name(text, fetch, via="you")
        return [found] if found else []
    url = text if re.match(r"https?://", text, re.I) else f"https://{text}"
    pairs = links_in(url)
    unread: PostingError | None = None
    if not pairs:  # the company's own careers page: look for its job board's links
        try:
            pairs = links_in(fetch(url))
        except PostingError as exc:
            unread = exc
    if not pairs:  # any other careers site: its sitemap and JobPosting records
        from jobhunt import sitemaps

        site = sitemaps.find_site(url, fetch)
        if site:
            return [Found("sitemap", site[0], site[1], "you")]
        if unread is not None:
            raise ValueError(f"Couldn't open that page ({unread}).") from unread
        raise LookupError(
            "That page doesn't link to a job board Job Hunter knows, and its site has no "
            "sitemap of job pages with JobPosting records. Try the company's name instead."
        )
    out = []
    for portal, slug in pairs[:3]:
        found = find_by_link(portal, slug, fetch, via="you")
        if found:
            out.append(found)
    return out


# --- a discovery round ----------------------------------------------------------------


@dataclass(slots=True)
class Discovery:
    found: list[Found] = field(default_factory=list)
    tried: int = 0
    unsure: int = 0


def discover(
    store: Any,  # explore.ListingStore
    *,
    names: Iterable[str],
    texts: Iterable[tuple[str, str]],
    fetch: Fetch,
    skip_companies: Iterable[str] = (),
    known_entries: Iterable[str] = (),
    today: date | None = None,
    names_limit: int = NAMES_PER_REFRESH,
    links_limit: int = LINKS_PER_REFRESH,
    workers: int = AT_ONCE,
) -> Discovery:
    """Look for new career pages: links first (one call each), then up to names_limit
    company names. Misses are remembered for FORGET_MISSES_DAYS; a site that rate-limits
    or doesn't answer is simply tried again next time."""
    today = today or date.today()
    recent = store.probed_since((today - timedelta(days=FORGET_MISSES_DAYS)).isoformat())
    rows = store.companies(ignored=True)
    have = {f"{r['portal']}:{r['slug']}" for r in rows} | set(known_entries)
    have_names = {name_key(r["name"]) for r in rows}
    have_names |= {name_key(e.split(":", 1)[1]) for e in known_entries}
    skip = {name_key(c) for c in skip_companies}

    links: dict[str, tuple[str, str, str]] = {}
    for company, text in texts:
        for portal, slug in links_in(text):
            key = f"{portal}:{slug}"
            if key in have or key in links or f"link {key}" in recent:
                continue
            if len(links) < links_limit:
                links[key] = (portal, slug, company)
    guesses: dict[str, str] = {}
    for name in names:
        key = name_key(name or "")
        if not worth_trying(name or "") or key in guesses or key in have_names or key in skip:
            continue
        if key in recent:
            continue
        guesses[key] = name
        if len(guesses) >= names_limit:
            break

    def by_link(item: tuple[str, str, str]) -> Found | Unsure | None:
        try:
            portal, slug, company = item
            return find_by_link(portal, slug, fetch, company)
        except Unsure as exc:
            return exc

    def by_name(name: str) -> Found | Unsure | None:
        try:
            return find_by_name(name, fetch)
        except Unsure as exc:
            return exc

    out = Discovery(tried=len(links) + len(guesses))
    day = today.isoformat()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        link_results = list(pool.map(by_link, links.values()))
        for key, result in zip(links, link_results, strict=True):
            if isinstance(result, Unsure):
                out.unsure += 1
                continue
            store.record_probe(f"link {key}", "found" if result else "miss", day)
            if (
                result
                and result.entry not in have
                and store.watch(result.portal, result.slug, result.name, result.via, day)
            ):
                have.add(result.entry)
                have_names.add(name_key(result.name))
                out.found.append(result)
        todo = {k: n for k, n in guesses.items() if k not in have_names}
        name_results = list(pool.map(by_name, todo.values()))
        for key, result in zip(todo, name_results, strict=True):
            if isinstance(result, Unsure):
                out.unsure += 1
                continue
            store.record_probe(key, f"found {result.entry}" if result else "miss", day)
            if (
                result
                and result.entry not in have
                and store.watch(result.portal, result.slug, result.name, result.via, day)
            ):
                have.add(result.entry)
                out.found.append(result)
    return out
