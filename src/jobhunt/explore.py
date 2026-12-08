"""Explore: a big pool of listings you filter yourself, before anything is scored.

Refreshing pulls listings from free sources (Himalayas, Jobicy, RemoteOK, Remotive, Dice
search pages, company career pages: the ones in config.yaml plus the ones Explore finds
or you add, see discover.py) and, if you set it up, Adzuna, whose free trial allows only
a few calls, so it is used only when you tick it and never past the number you allow.
Nothing here uses AI: a listing is scored only after you click Add, when it goes onto your
board like any other job.

Listings live in their own file (~/JobHunt/explore.db) and are forgotten 21 days after a
refresh last saw them.
"""

from __future__ import annotations

import html
import json
import os
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from jobhunt import crawl, discover, ranking, search, signals, sitemaps
from jobhunt import sources as sources_mod
from jobhunt.config import Config
from jobhunt.db import Job, dedupe_key, normalize_url
from jobhunt.posting import PostingError, fetch_api, fetch_html, html_to_text
from jobhunt.search import drop_reason, has_job_type, is_remote
from jobhunt.sources import dice_search_url, read_board, topic_words

Fetch = Callable[[str], str]
Say = Callable[[str], None]

KEEP_DAYS = 21
INACTIVE_AFTER = 3  # failed runs in a row before a company's page stops being read
SOURCES = {
    "himalayas": "Himalayas",
    "jobicy": "Jobicy",
    "remoteok": "Remote OK",
    "remotive": "Remotive",
    "dice": "Dice",
    "indeed": "Indeed",
    "linkedin": "LinkedIn",
    "portals": "Company career pages",
    "adzuna": "Adzuna",
    "alerts": "Job alert emails",
    "students": "Internship & new-grad lists",
    "sent": "Your saved searches",
}
# Titles that look like software roles: a filter you can tick on the page.
SOFTWARE = re.compile(
    r"\b(develop(er|ment)|engineer(ing)?|programmer|architect|devops|sre|full[\s-]?stack|"
    r"back[\s-]?end|front[\s-]?end|software|python|django|java|react|node|cloud|data|"
    r"platform|api|web)\b",
    re.IGNORECASE,
)
US_OK = re.compile(
    r"\b(us|u\.s\.|usa|united states|america|americas|north america|anywhere|worldwide|"
    r"global|remote)\b",
    re.IGNORECASE,
)
US_STATES = re.compile(
    r"\b(alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|"
    r"georgia|hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|"
    r"massachusetts|michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|"
    r"new hampshire|new jersey|new mexico|new york|north carolina|north dakota|ohio|oklahoma|"
    r"oregon|pennsylvania|rhode island|south carolina|south dakota|tennessee|texas|utah|"
    r"vermont|virginia|washington|west virginia|wisconsin|wyoming|district of columbia)\b",
    re.IGNORECASE,
)
# "Austin, TX": a state code after a comma (capitals only, so "in" or "or" never count)
US_CODES = re.compile(
    r",\s*(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|"
    r"NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b"
)


def open_to_us(location: str) -> bool:
    """No place given, or one in (or open to) the United States."""
    loc = location.strip()
    return not loc or any(p.search(loc) for p in (US_OK, US_STATES, US_CODES))


@dataclass(slots=True)
class Listing:
    url: str
    source: str
    title: str
    company: str = ""
    location: str = ""
    remote: bool | None = None
    job_type: str = ""
    salary: str = ""
    posted: str = ""  # YYYY-MM-DD
    description: str = ""
    search: str = ""
    id: int | None = None
    contract: bool = False
    us_ok: bool = True
    software: bool = True  # the title looks like a software role
    excluded: str = ""  # why your title/company rules would skip it ("" = they don't)
    workplace: str = ""  # remote, hybrid, onsite or "" (see ranking.py)
    kinds: str = " "  # job types, space separated with spaces around: " contract c2c "
    level: str = ""  # junior, mid, senior, lead or ""
    pay_value: float | None = None  # lowest yearly pay, for sorting
    match: int | None = None  # how much of your resume it mentions, 0-100
    apply_url: str = ""  # the company's own apply link, when the job board gives it
    job_key: str = ""  # the hiring system's own job id, when it has one (dedupe key)
    agency: str = ""  # why it looks like a staffing agency's listing ("" = it doesn't)
    reposted: bool = False  # came back after being gone, or on several company boards
    evergreen: bool = False  # "Talent Pool", "General Application"...
    visa: str = " "  # what the posting says about visas: " no-sponsor clearance " (signals)
    visa_note: str = ""  # the words it says it in
    terms: str = " "  # internship terms, space separated with spaces around: " summer-2027 "
    found: str = ""
    seen: str = ""

    def as_job(self) -> Job:
        return Job(
            url=self.url,
            title=self.title,
            company=self.company or None,
            location=self.location or None,
            site=SOURCES.get(self.source, self.source),
            remote=self.remote,
            job_type=self.job_type or None,
            salary=self.salary or None,
            date_posted=self.posted or None,
            description=self.description or None,
            search=f"Explore ({SOURCES.get(self.source, self.source)})",
            url_direct=self.apply_url or None,
        )


def _finish(item: Listing) -> Listing:
    """Work out the flags the filters use."""
    job = item.as_job()
    if item.remote is None:
        item.remote = is_remote(job)
    item.contract = has_job_type(job, "contract")
    loc = item.location.strip()
    item.us_ok = open_to_us(loc)
    item.title = " ".join(item.title.split())[:200]
    item.company = " ".join(item.company.split())[:120]
    item.location = " ".join(loc.split())[:160]
    for key, value in ranking.tags(
        remote=item.remote,
        location=item.location,
        title=item.title,
        job_type=item.job_type,
        description=item.description,
        salary=item.salary,
    ).items():
        setattr(item, key, value)
    item.evergreen = signals.evergreen(item.title)
    item.terms = _terms(item.job_type, item.title)
    return item


_TERM = re.compile(r"\b(spring|summer|fall|autumn|winter)\s*'?(20\d\d|\d\d)\b", re.I)


def _terms(job_type: str, title: str) -> str:
    """Internship terms the listing names ("Summer 2027" -> " summer-2027 ")."""
    found = []
    for season, year in _TERM.findall(f"{job_type} {title}"):
        name = "fall" if season.lower() == "autumn" else season.lower()
        found.append(f"{name}-{year if len(year) == 4 else '20' + year}")
    return f" {' '.join(dict.fromkeys(found))} " if found else " "


def term_choices(today: date) -> list[str]:
    """The terms Explore offers: this year's and next year's."""
    return [f"{s}-{y}" for y in (today.year, today.year + 1)
            for s in ("spring", "summer", "fall", "winter")]  # fmt: skip


def _plain(text: str) -> str:
    """Text with any HTML tags removed (Adzuna marks matched words with <strong>)."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


def _day(value: Any) -> str:
    if value in (None, ""):
        return ""
    if isinstance(value, (int, float)):
        secs = value / 1000 if value > 10**11 else value
        return datetime.fromtimestamp(secs, UTC).date().isoformat()
    return str(value)[:10]


def _pay(lo: Any, hi: Any, period: str = "", currency: str = "USD") -> str:
    nums = [float(v) for v in (lo, hi) if isinstance(v, (int, float)) and v]
    if not nums:
        return ""
    sign = "$" if (currency or "USD") == "USD" else f"{currency} "
    text = "-".join(dict.fromkeys(f"{sign}{n:,.0f}" for n in nums))
    return f"{text} {period}".strip()


def _places(value: Any) -> str:
    if isinstance(value, list):
        names = [str(v) for v in value if v]
        if len(names) > 4:
            us = " (incl. United States)" if "United States" in names else ""
            return f"{len(names)} countries{us}"
        return ", ".join(names)
    return str(value or "")


# --- the free sources ------------------------------------------------------------------


def himalayas(cfg: Config, fetch: Fetch, pages: int = 3) -> list[Listing]:
    kind = {"contract": "Contractor", "fulltime": "Full Time", "parttime": "Part Time"}
    out = []
    for term in cfg.search_terms:
        for page in range(1, pages + 1):
            params = {"q": term, "country": "US", "page": page}
            if cfg.job_type in kind:
                params["employment_type"] = kind[cfg.job_type]
            data = json.loads(fetch("https://himalayas.app/jobs/api/search?" + urlencode(params)))
            jobs = data.get("jobs") or []
            for j in jobs:
                out.append(
                    Listing(
                        url=str(j.get("applicationLink") or j.get("guid") or ""),
                        source="himalayas",
                        title=str(j.get("title") or ""),
                        company=str(j.get("companyName") or ""),
                        location=_places(j.get("locationRestrictions")) or "Anywhere",
                        remote=True,
                        job_type=str(j.get("employmentType") or "").replace(
                            "Contractor", "contract"
                        ),
                        salary=_pay(
                            j.get("minSalary"),
                            j.get("maxSalary"),
                            str(j.get("salaryPeriod") or ""),
                            str(j.get("currency") or "USD"),
                        ),
                        posted=_day(j.get("pubDate")),
                        description=html_to_text(str(j.get("description") or "")),
                        search=term,
                    )
                )
            if len(jobs) < 20:
                break
    return out


def jobicy(cfg: Config, fetch: Fetch) -> list[Listing]:
    data = json.loads(fetch("https://jobicy.com/api/v2/remote-jobs?count=100&geo=usa&industry=dev"))
    out = []
    for j in data.get("jobs") or []:
        kinds = j.get("jobType") or []
        out.append(
            Listing(
                url=str(j.get("url") or ""),
                source="jobicy",
                title=str(j.get("jobTitle") or ""),
                company=str(j.get("companyName") or ""),
                location=str(j.get("jobGeo") or ""),
                remote=True,
                job_type=", ".join(str(k) for k in kinds),
                salary=_pay(
                    j.get("salaryMin"),
                    j.get("salaryMax"),
                    str(j.get("salaryPeriod") or ""),
                    str(j.get("salaryCurrency") or "USD"),
                ),
                posted=_day(j.get("pubDate")),
                description=html_to_text(str(j.get("jobDescription") or "")),
            )
        )
    return out


def remoteok(cfg: Config, fetch: Fetch) -> list[Listing]:
    data = json.loads(fetch("https://remoteok.com/api"))
    out = []
    for j in data:
        if not isinstance(j, dict) or not j.get("position"):
            continue  # the first entry is their terms of use
        tags = " ".join(str(t) for t in j.get("tags") or [])
        out.append(
            Listing(
                url=str(j.get("url") or ""),
                source="remoteok",
                title=str(j.get("position") or ""),
                company=str(j.get("company") or ""),
                location=str(j.get("location") or ""),
                remote=True,
                job_type="contract" if re.search(r"\bcontract", tags, re.I) else "",
                salary=_pay(j.get("salary_min"), j.get("salary_max"), "yearly"),
                posted=_day(j.get("date")),
                description=html_to_text(str(j.get("description") or "")),
            )
        )
    return out


def remotive(cfg: Config, fetch: Fetch) -> list[Listing]:
    data = json.loads(fetch("https://remotive.com/api/remote-jobs?category=software-dev"))
    out = []
    for j in data.get("jobs") or []:
        out.append(
            Listing(
                url=str(j.get("url") or ""),
                source="remotive",
                title=str(j.get("title") or ""),
                company=str(j.get("company_name") or ""),
                location=str(j.get("candidate_required_location") or ""),
                remote=True,
                job_type=str(j.get("job_type") or "").replace("_", ""),
                salary=str(j.get("salary") or ""),
                posted=_day(j.get("publication_date")),
                description=html_to_text(str(j.get("description") or "")),
            )
        )
    return out


_AGO = re.compile(r"^(\d+)\+?\s*([mhdw])\s*ago$", re.I)
_PAY = re.compile(r"(\$|\d+\s*[-\u2013]\s*\d+|\d{2,}|depends on experience|doe)", re.I)
_DICE_TYPES = re.compile(r"^(contract|full[\s-]?time|part[\s-]?time|third party|temporary)$", re.I)


def _ago(text: str, today: date) -> str:
    t = text.strip().lower()
    if t in ("today", "just now", "new"):
        return today.isoformat()
    if t == "yesterday":
        return (today - timedelta(days=1)).isoformat()
    m = _AGO.match(t)
    if not m:
        return ""
    n, unit = int(m.group(1)), m.group(2).lower()
    days = {"m": 0, "h": 0, "d": n, "w": 7 * n}[unit]
    return (today - timedelta(days=days)).isoformat()


def dice_cards(html: str, term: str = "", today: date | None = None) -> list[Listing]:
    """The job cards on a Dice search page: title, company, place, age, type, pay."""
    from bs4 import BeautifulSoup

    today = today or date.today()
    out = []
    for card in BeautifulSoup(html, "html.parser").select("[data-testid=job-card]"):
        link = card.select_one('a[href*="/job-detail/"]')
        if link is None:
            continue
        url = urljoin("https://www.dice.com/", str(link.get("href"))).split("?")[0]
        label = str(link.get("aria-label") or "")
        title = re.sub(r"^View Details for\s+|\s*\([0-9a-f]{20,}\)$", "", label).strip()
        company = ""
        for a in card.select('a[href*="companyname="]'):
            company = parse_qs(urlsplit(str(a.get("href"))).query).get("companyname", [""])[0]
        sep = "\u2063"  # titles may contain "|" themselves
        parts = [p for p in card.get_text(sep, strip=True).split(sep) if p.strip() not in ("•",)]
        title = title or (parts[0] if parts else "")

        def same(a: str, b: str) -> bool:
            return " ".join(a.split()).lower() == " ".join(b.split()).lower()

        rest = [p for p in parts if not any(same(p, x) for x in (title, company, "Easy Apply"))]
        if not company and len(rest) > 1 and not _ago(rest[1], today):
            company = rest.pop(0)  # no company link on this card: the name comes first
        location = rest[0] if rest else ""
        posted, kinds, pay, summary = "", [], "", ""
        for p in rest[1:]:
            if not posted and _ago(p, today):
                posted = _ago(p, today)
            elif all(_DICE_TYPES.match(k.strip()) for k in p.split(",")):
                kinds.append(p)
            elif len(p) > 100:
                summary = summary or p  # a teaser of the description
            elif not pay and _PAY.search(p) and not _AGO.match(p):
                pay = p
        out.append(
            Listing(
                url=url,
                source="dice",
                title=title,
                company=company,
                location=location,
                remote=True if location.lower().startswith("remote") else None,
                job_type=", ".join(kinds),
                salary=pay,
                posted=posted,
                description=summary,
                search=term,
            )
        )
    return out


def dice(cfg: Config, fetch: Fetch, pages: int = 3) -> list[Listing]:
    out = []
    for term in cfg.search_terms:
        for page in range(1, pages + 1):
            cards = dice_cards(fetch(f"{dice_search_url(term, cfg)}&page={page}"), term)
            out += cards
            if len(cards) < 20:
                break
            time.sleep(0.5)
    return out


def portal_listings(
    portal: str,
    slug: str,
    fetch: Fetch,
    seen: Callable[[str], bool] | None = None,
    wanted: sources_mod.Wanted | None = None,
) -> list[Listing]:
    def key(url: str) -> str:  # Workday: the job id, the same in every place it is posted
        if portal != "workday":
            return ""
        got = sources_mod.workday_id(url.split("?")[0])
        return f"workday:{slug.split('/')[0]}:{got.lower()}" if got else ""

    return [
        _portal_listing(job, slug, key(job.url))
        for job in read_board(portal, slug, fetch, seen, wanted)
    ]


def _portal_listing(job: Job, slug: str, job_key: str = "") -> Listing:
    return Listing(
        url=job.url,
        source="portals",
        title=job.title,
        company=job.company or slug,
        location=job.location or "",
        remote=job.remote,
        job_type=job.job_type or "",
        salary=job.salary or "",
        posted=job.date_posted or "",
        description=job.description or "",
        job_key=job_key,
    )


def sitemap_listings(
    slug: str, fetch: Fetch, store: ListingStore, today: str | None = None
) -> tuple[list[Listing], int] | None:
    """A careers site read through its sitemap: at most once a day (None if it was read
    today already). Its job pages already stored with their text aren't read again, only
    marked as still listed. Returns (listings read now, job pages the site lists)."""
    day = today or date.today().isoformat()
    mark = f"sitemap_read:{slug}"
    if store.get_meta(mark) == day:
        return None
    jobs, live = sitemaps.read_site(slug, fetch, store.has_text)
    store.touch(live, day)
    store.set_meta(mark, day)
    return [_portal_listing(job, slug) for job in jobs], len(live)


def watched_boards(cfg: Config, store: ListingStore) -> list[str]:
    """portal:slug for the companies in config.yaml, then the active ones in Explore's list,
    the ones not checked for longest first."""
    out = dict.fromkeys(cfg.companies)
    for r in store.companies(oldest_first=True):
        out.setdefault(f"{r['portal']}:{r['slug']}", None)
    return list(out)


SEEDS_PER_REFRESH = 200  # Common Crawl ids checked on each refresh, while any are queued
BUDGET_SECONDS = 600  # reading career pages stops starting new ones after this long


class _Skipped:
    """Not read: the time budget ran out first (read first on the next run)."""


def read_portals(
    entries: list[str],
    store: ListingStore,
    fetch: Fetch,
    errors: list[str],
    workers: int = 8,
    deadline: float | None = None,
    wanted: sources_mod.Wanted | None = None,
) -> tuple[list[Listing], int]:
    """These career pages (portal:slug), a few at a time. One failing doesn't stop the rest.
    Past the deadline (time.monotonic()) no new page is started. Returns (listings, how many
    were left for next time)."""
    from concurrent.futures import ThreadPoolExecutor

    def one(entry: str) -> tuple[list[Listing], int] | Exception | _Skipped | None:
        if deadline is not None and time.monotonic() >= deadline:
            return _Skipped()
        portal, slug = entry.split(":", 1)
        try:
            if portal == "sitemap":
                return sitemap_listings(slug, fetch, store)  # None: read today already
            got = portal_listings(portal, slug, fetch, store.has_text, wanted)
            return got, len(got)
        except (PostingError, ValueError, KeyError, TypeError) as exc:
            return exc

    out: list[Listing] = []
    failed: list[str] = []
    left = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for entry, got in zip(entries, pool.map(one, entries), strict=True):
            portal, slug = entry.split(":", 1)
            if isinstance(got, _Skipped):
                left += 1
                continue
            if got is None:  # a careers site already read today
                continue
            if isinstance(got, Exception):
                failed.append(f"{entry} ({got})")
                soft = "HTTP 429" in str(got) or "couldn't reach" in str(got)
                store.checked(portal, slug, None, soft=soft)
                continue
            store.checked(portal, slug, got[1])
            out += got[0]
    if failed:
        more = f" and {len(failed) - 3} more" if len(failed) > 3 else ""
        errors.append(f"couldn't read {', '.join(failed[:3])}{more}")
    return out, left


# Indeed and LinkedIn through JobSpy (no login), with the same limits as saved searches:
# most results per search term. LinkedIn also runs at most 8 searches, a few seconds apart,
# and stops for the run when it says too many requests.
JOBSPY: dict[str, int] = {"indeed": 100, "linkedin": search.LINKEDIN_RESULTS}


def jobspy_listings(
    cfg: Config, site: str, scrape: search.Scraper | None, errors: list[str]
) -> list[Listing]:
    out = []
    for row, label in search.site_rows(cfg, site, scrape, errors, results=JOBSPY[site]):
        try:
            job, _ = search.row_to_job(row, label)
        except (KeyError, TypeError, ValueError):
            continue
        direct = job.url_direct or ""
        out.append(
            Listing(
                url=job.url,
                source=site,
                title=job.title,
                company=job.company or "",
                location=job.location or "",
                remote=job.remote,
                job_type=job.job_type or "",
                salary=job.salary or "",
                posted=_day(job.date_posted),
                description=job.description or "",
                search=label,
                apply_url=direct if direct.startswith(("https://", "http://")) else "",
            )
        )
    return out


# Students' lists: the internship and new-grad lists students already use, which SimplifyJobs
# keeps on GitHub (each entry links to the employer's own posting). They are read on your Mac
# on each refresh; only the facts are kept (company, title, places, dates, the link) and
# nothing from them is put in this repository. Their sponsorship field is nearly always
# "Other" (unknown), so only "does not sponsor" and "citizens only" are used.
STUDENT_LISTS = (
    ("internship", "https://raw.githubusercontent.com/SimplifyJobs/Summer2026-Internships/dev/"
                   ".github/scripts/listings.json"),
    ("new grad", "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/"
                 ".github/scripts/listings.json"),
)  # fmt: skip
STUDENT_LIST_PAGE = "https://github.com/SimplifyJobs"
_LIST_SAYS = {
    "does not offer sponsorship": "The list says this job does not offer visa sponsorship.",
    "u.s. citizenship is required": "The list says U.S. citizenship is required.",
}


def student_lists(cfg: Config, fetch: Fetch) -> list[Listing]:
    out: list[Listing] = []
    for kind, url in STUDENT_LISTS:
        data = json.loads(fetch(url))
        if not isinstance(data, list):
            raise ValueError("the list isn't in the expected form")
        for j in data:
            if not isinstance(j, dict) or not j.get("active") or not j.get("is_visible", True):
                continue
            places = [str(x) for x in j.get("locations") or [] if x]
            terms = [str(t) for t in j.get("terms") or [] if t and str(t) != "N/A"]
            degrees = [str(d) for d in j.get("degrees") or [] if d]
            what = "Internship" if kind == "internship" else "New grad"
            notes = [
                f"From the {kind} list SimplifyJobs keeps on GitHub"
                + (f" ({j['category']})." if j.get("category") else "."),
                f"Terms: {', '.join(terms)}." if terms else "",
                f"Degrees: {', '.join(degrees)}." if degrees else "",
                _LIST_SAYS.get(str(j.get("sponsorship") or "").strip().lower(), ""),
            ]
            out.append(
                Listing(
                    url=str(j.get("url") or "").strip(),
                    source="students",
                    title=str(j.get("title") or ""),
                    company=str(j.get("company_name") or ""),
                    location=", ".join(places[:4])
                    + (f" and {len(places) - 4} more" if len(places) > 4 else ""),
                    job_type=", ".join([what, *terms]),
                    posted=_day(j.get("date_posted")),
                    description=" ".join(n for n in notes if n),
                    search=f"{what} list",
                )
            )
    return out


FREE: dict[str, Callable[[Config, Fetch], list[Listing]]] = {
    "himalayas": himalayas,
    "jobicy": jobicy,
    "remoteok": remoteok,
    "remotive": remotive,
    "dice": dice,
    "students": student_lists,
}


# --- Adzuna: your own key, a strict call budget ----------------------------------------


@dataclass(slots=True)
class AdzunaSettings:
    app_id: str = ""
    app_key: str = ""
    call_limit: int = 25  # the free trial's total; raise it if you subscribe
    calls_used: int = 0
    log: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return bool(self.app_id and self.app_key)

    @property
    def calls_left(self) -> int:
        return max(0, self.call_limit - self.calls_used)

    def public(self) -> dict[str, Any]:
        """What the board may show: never the key itself."""
        return {
            "ready": self.ready,
            "app_id_end": self.app_id[-4:] if self.app_id else "",
            "call_limit": self.call_limit,
            "calls_used": self.calls_used,
            "calls_left": self.calls_left,
        }


def adzuna_path(root: Path) -> Path:
    return root / "adzuna.json"


_ADZUNA_LOCK = threading.Lock()


def load_adzuna(root: Path) -> AdzunaSettings:
    try:
        raw = json.loads(adzuna_path(root).read_text())
    except (OSError, ValueError):
        return AdzunaSettings()
    return AdzunaSettings(
        app_id=str(raw.get("app_id") or ""),
        app_key=str(raw.get("app_key") or ""),
        call_limit=int(raw.get("call_limit") or 25),
        calls_used=int(raw.get("calls_used") or 0),
        log=[str(x) for x in raw.get("log") or []][-50:],
    )


def save_adzuna(root: Path, s: AdzunaSettings) -> None:
    path = adzuna_path(root)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(asdict(s), f, indent=2)
    tmp.replace(path)


def update_adzuna(root: Path, values: dict[str, Any]) -> AdzunaSettings:
    """Save what you typed on the board. An empty key box keeps the saved key."""
    with _ADZUNA_LOCK:
        s = load_adzuna(root)
        app_id = str(values.get("app_id") or "").strip()
        app_key = str(values.get("app_key") or "").strip()
        for value, name in ((app_id, "App ID"), (app_key, "App Key")):
            if value and not re.fullmatch(r"[A-Za-z0-9]{4,64}", value):
                raise ValueError(f"That {name} doesn't look right: letters and digits only.")
        if values.get("forget"):
            s.app_id = s.app_key = ""
        if app_id:
            s.app_id = app_id
        if app_key:
            s.app_key = app_key
        if values.get("call_limit") not in (None, ""):
            limit = int(values["call_limit"])
            if not 0 <= limit <= 100_000:
                raise ValueError("The call limit must be between 0 and 100000.")
            s.call_limit = limit
        save_adzuna(root, s)
        return s


def _take_call(root: Path) -> AdzunaSettings | None:
    """Count one call before making it; None when the budget is spent."""
    with _ADZUNA_LOCK:
        s = load_adzuna(root)
        if not s.ready or s.calls_left <= 0:
            return None
        s.calls_used += 1
        save_adzuna(root, s)
        return s


ADZUNA_PAGES = 2  # calls per refresh: 50 jobs each


def adzuna_words(cfg: Config) -> tuple[str, str]:
    """(any of, all of): your skills, and what every posting must say somewhere."""
    broad = {"aws", "azure", "gcp", "cloud", "sql"}  # alone, these pull in every IT job
    any_of = " ".join(w for w in topic_words(cfg) if w not in broad) or " ".join(cfg.search_terms)
    must = [w for w, on in (("remote", cfg.remote_only), ("contract", cfg.job_type == "contract"))
            if on]  # fmt: skip
    return any_of, " ".join(must)


def adzuna_url(s: AdzunaSettings, cfg: Config, page: int = 1) -> str:
    """One broad search: any of your skills, plus 'remote' and 'contract' anywhere in the
    posting. (Adzuna's own contract filter misses most US ads: they leave that field empty.)"""
    any_of, must = adzuna_words(cfg)
    params: dict[str, Any] = {
        "app_id": s.app_id,
        "app_key": s.app_key,
        "results_per_page": 50,
        "what_or": any_of,
        "max_days_old": max(1, (cfg.hours_old or 24 * 14) // 24),
        "content-type": "application/json",
    }
    if must:
        params["what_and"] = must
    skip = " ".join(w for w in cfg.exclude_title_words if " " not in w)
    if skip:
        params["what_exclude"] = skip
    return f"https://api.adzuna.com/v1/api/jobs/us/search/{page}?" + urlencode(params)


def adzuna(
    cfg: Config, fetch: Fetch, *, max_calls: int, say: Say = lambda _m: None
) -> tuple[list[Listing], int]:
    """Page after page of one search, never past your budget. Returns (listings, calls)."""
    out: list[Listing] = []
    made = 0
    any_of, must = adzuna_words(cfg)
    label = f"Adzuna: {any_of}" + (f" + {must}" if must else "")
    for page in range(1, max_calls + 1):
        s = _take_call(cfg.root)
        if s is None:
            say("Adzuna: no calls left in the budget you set.")
            break
        made += 1
        try:
            data = json.loads(fetch(adzuna_url(s, cfg, page)))
        except PostingError as exc:
            msg = str(exc).replace(s.app_key, "…").replace(s.app_id, "…")
            if "401" in msg or "403" in msg:
                msg = "Adzuna refused the App ID / Key (is the account activated?)"
            raise PostingError(msg) from None
        results = data.get("results") or []
        for j in results:
            loc = (j.get("location") or {}).get("display_name") or ""
            kind = str(j.get("contract_type") or "")
            if not kind and "contract" in must:
                kind = "contract (the posting mentions it)"
            out.append(
                Listing(
                    url=str(j.get("redirect_url") or ""),
                    source="adzuna",
                    title=_plain(str(j.get("title") or "")),
                    company=str((j.get("company") or {}).get("display_name") or ""),
                    location=str(loc),
                    remote=True if "remote" in must else None,
                    job_type=kind,
                    salary=_pay(j.get("salary_min"), j.get("salary_max"), "yearly"),
                    posted=_day(j.get("created")),
                    description=_plain(str(j.get("description") or "")),
                    search=label,
                )
            )
        if len(results) < 50:
            break
    return out, made


# --- the store -------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
    id          INTEGER PRIMARY KEY,
    url         TEXT NOT NULL UNIQUE,
    dedupe_key  TEXT NOT NULL,
    source      TEXT NOT NULL,
    title       TEXT NOT NULL,
    company     TEXT NOT NULL DEFAULT '',
    location    TEXT NOT NULL DEFAULT '',
    remote      INTEGER,
    contract    INTEGER NOT NULL DEFAULT 0,
    us_ok       INTEGER NOT NULL DEFAULT 1,
    job_type    TEXT NOT NULL DEFAULT '',
    salary      TEXT NOT NULL DEFAULT '',
    posted      TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    search      TEXT NOT NULL DEFAULT '',
    found       TEXT NOT NULL,
    seen        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS listings_key ON listings (dedupe_key);
CREATE TABLE IF NOT EXISTS refreshes (
    at      TEXT NOT NULL,
    summary TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS companies (
    portal  TEXT NOT NULL,
    slug    TEXT NOT NULL,
    name    TEXT NOT NULL DEFAULT '',
    via     TEXT NOT NULL DEFAULT '',
    added   TEXT NOT NULL,
    checked TEXT NOT NULL DEFAULT '',
    jobs    INTEGER,
    ignored INTEGER NOT NULL DEFAULT 0,
    status  TEXT NOT NULL DEFAULT 'active',
    misses  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (portal, slug)
);
CREATE TABLE IF NOT EXISTS seeds (
    portal  TEXT NOT NULL,
    slug    TEXT NOT NULL,
    added   TEXT NOT NULL,
    checked TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (portal, slug)
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS history (
    key     TEXT PRIMARY KEY,
    first   TEXT NOT NULL,
    last    TEXT NOT NULL,
    url     TEXT NOT NULL DEFAULT '',
    posted  TEXT NOT NULL DEFAULT '',
    hosts   TEXT NOT NULL DEFAULT '',
    reposts INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS probes (
    name    TEXT PRIMARY KEY,
    checked TEXT NOT NULL,
    result  TEXT NOT NULL
);
"""
COLUMNS = (
    "url", "dedupe_key", "source", "title", "company", "location", "remote", "contract",
    "us_ok", "job_type", "salary", "posted", "description", "search", "found", "seen",
    "software", "excluded", "workplace", "kinds", "level", "pay_value", "match", "apply_url",
    "agency", "reposted", "evergreen", "visa", "visa_note", "terms",
)  # fmt: skip
NEW_LISTING_COLUMNS = (
    ("software", "INTEGER NOT NULL DEFAULT 1"),
    ("excluded", "TEXT NOT NULL DEFAULT ''"),
    ("workplace", "TEXT NOT NULL DEFAULT ''"),
    ("kinds", "TEXT NOT NULL DEFAULT ' '"),
    ("level", "TEXT NOT NULL DEFAULT ''"),
    ("pay_value", "REAL"),
    ("match", "INTEGER"),
    ("apply_url", "TEXT NOT NULL DEFAULT ''"),
    ("agency", "TEXT NOT NULL DEFAULT ''"),
    ("reposted", "INTEGER NOT NULL DEFAULT 0"),
    ("evergreen", "INTEGER NOT NULL DEFAULT 0"),
    ("visa", "TEXT NOT NULL DEFAULT ' '"),
    ("visa_note", "TEXT NOT NULL DEFAULT ''"),
    ("terms", "TEXT NOT NULL DEFAULT ' '"),
)
SEARCH_SCHEMA = """
CREATE INDEX IF NOT EXISTS listings_age ON listings (COALESCE(NULLIF(posted, ''), found));
CREATE INDEX IF NOT EXISTS listings_match ON listings (match);
CREATE INDEX IF NOT EXISTS listings_pay ON listings (pay_value);
CREATE INDEX IF NOT EXISTS listings_source ON listings (source);
CREATE INDEX IF NOT EXISTS listings_company ON listings (company COLLATE NOCASE);
CREATE VIRTUAL TABLE IF NOT EXISTS listings_fts USING fts5(
    title, company, location, description,
    content='listings', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS listings_fts_ai AFTER INSERT ON listings BEGIN
    INSERT INTO listings_fts (rowid, title, company, location, description)
    VALUES (new.id, new.title, new.company, new.location, new.description);
END;
CREATE TRIGGER IF NOT EXISTS listings_fts_ad AFTER DELETE ON listings BEGIN
    INSERT INTO listings_fts (listings_fts, rowid, title, company, location, description)
    VALUES ('delete', old.id, old.title, old.company, old.location, old.description);
END;
CREATE TRIGGER IF NOT EXISTS listings_fts_au AFTER UPDATE OF title, company, location,
    description ON listings BEGIN
    INSERT INTO listings_fts (listings_fts, rowid, title, company, location, description)
    VALUES ('delete', old.id, old.title, old.company, old.location, old.description);
    INSERT INTO listings_fts (rowid, title, company, location, description)
    VALUES (new.id, new.title, new.company, new.location, new.description);
END;
"""
SEARCH_VERSION = "5"  # bump to work out the search columns again for stored listings


class ListingStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(listings)")}
        for name, decl in NEW_LISTING_COLUMNS:
            if name not in cols:  # files made by older versions
                self._conn.execute(f"ALTER TABLE listings ADD COLUMN {name} {decl}")
        self._conn.executescript(SEARCH_SCHEMA)
        self.matcher: ranking.Matcher | None = None  # set by use_resume()
        self.agencies = signals.Agencies()  # text rules only, until use_agencies()
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(companies)")}
        for name, decl in (
            ("status", "TEXT NOT NULL DEFAULT 'active'"),
            ("misses", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if name not in cols:
                self._conn.execute(f"ALTER TABLE companies ADD COLUMN {name} {decl}")
        self._recheck_us()
        if self.get_meta("search_version") != SEARCH_VERSION:
            self._backfill()

    def close(self) -> None:
        self._conn.close()

    def _backfill(self) -> None:
        """Listings stored by an older version: work out their search columns and index."""
        with self._lock, self._conn as c:
            rows = c.execute(
                "SELECT id, remote, location, title, job_type, description, salary FROM listings"
            ).fetchall()
            c.executemany(
                "UPDATE listings SET workplace = ?, kinds = ?, level = ?, pay_value = ? "
                "WHERE id = ?",
                [
                    (*ranking.tags(
                        remote=None if r["remote"] is None else bool(r["remote"]),
                        location=r["location"], title=r["title"], job_type=r["job_type"],
                        description=r["description"], salary=r["salary"],
                    ).values(), r["id"])
                    for r in rows
                ],
            )  # fmt: skip
            more = c.execute(
                "SELECT id, url, source, company, title, posted, found, seen FROM listings"
            ).fetchall()
            c.executemany(
                "UPDATE listings SET evergreen = ? WHERE id = ?",
                [(int(signals.evergreen(r["title"])), r["id"]) for r in more],
            )
            c.executemany(
                "UPDATE listings SET terms = ? WHERE id = ?",
                [
                    (_terms(r["job_type"], r["title"]), r["id"])
                    for r in c.execute("SELECT id, title, job_type FROM listings").fetchall()
                ],
            )
            texts = c.execute("SELECT id, title, description FROM listings").fetchall()
            c.executemany(
                "UPDATE listings SET visa = ?, visa_note = ? WHERE id = ?",
                [(*_visa(r["title"], r["description"]), r["id"]) for r in texts],
            )
            c.executemany(  # what Explore has seen so far starts the repost history
                "INSERT OR IGNORE INTO history (key, first, last, url, posted, hosts) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (dedupe_key(r["company"], r["title"]), r["found"], r["seen"], r["url"],
                     r["posted"], (urlsplit(r["url"]).hostname or "")
                     if r["source"] == "portals" else "")
                    for r in more
                    if r["company"]
                ],
            )  # fmt: skip
            c.execute("INSERT INTO listings_fts (listings_fts) VALUES ('rebuild')")
            c.execute("INSERT OR REPLACE INTO meta VALUES ('search_version', ?)", (SEARCH_VERSION,))
            c.execute("DELETE FROM meta WHERE key IN ('match_for', 'agency_for')")  # again

    # --- your resume match ------------------------------------------------------------

    def use_resume(self, master: dict[str, Any] | None) -> bool:
        """Score listings against this resume (None: no resume, no scores). Rescores every
        stored listing only when the resume's skills or titles changed. Returns whether a
        resume is in use."""
        matcher = ranking.matcher_for(master)
        self.matcher = None if matcher.terms.empty else matcher
        mark = "none" if self.matcher is None else matcher.terms.fingerprint()
        if self.get_meta("match_for") == mark:
            return self.matcher is not None
        with self._lock, self._conn as c:
            if self.matcher is None:
                c.execute("UPDATE listings SET match = NULL")
            else:
                rows = c.execute("SELECT id, title, description FROM listings").fetchall()
                c.executemany(
                    "UPDATE listings SET match = ? WHERE id = ?",
                    [(matcher.score(r["title"], r["description"]), r["id"]) for r in rows],
                )
            c.execute("INSERT OR REPLACE INTO meta VALUES ('match_for', ?)", (mark,))
        return self.matcher is not None

    def use_agencies(self, names: list[str] | tuple[str, ...]) -> None:
        """Mark staffing agencies' listings with your known-agencies list; every stored
        listing is marked again only when the list (or the rules' version) changed."""
        self.agencies = signals.Agencies(names)
        mark = self.agencies.fingerprint()
        if self.get_meta("agency_for") == mark:
            return
        with self._lock, self._conn as c:
            rows = c.execute(
                "SELECT id, url, company, substr(description, 1, 6000) AS text FROM listings"
            ).fetchall()
            c.executemany(
                "UPDATE listings SET agency = ? WHERE id = ?",
                [(self.agencies.reason(r["url"], r["company"], r["text"]), r["id"]) for r in rows],
            )
            c.execute("INSERT OR REPLACE INTO meta VALUES ('agency_for', ?)", (mark,))

    def _history(self, c: sqlite3.Connection, item: Listing, url: str, today: str) -> bool:
        """Note this posting in the history (which outlives listings) and say whether it
        looks reposted: back with a new link or date after GONE_DAYS away, or on more than
        one of the company's own boards."""
        if not item.company:
            return False
        key = dedupe_key(item.company, item.title)
        host = (urlsplit(url).hostname or "") if item.source == "portals" else ""
        h = c.execute("SELECT * FROM history WHERE key = ?", (key,)).fetchone()
        if h is None:
            c.execute(
                "INSERT INTO history (key, first, last, url, posted, hosts) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (key, today, today, url, item.posted, host),
            )
            return False
        away = (date.fromisoformat(today) - timedelta(days=signals.GONE_DAYS)).isoformat()
        changed = url != h["url"] or bool(
            item.posted and h["posted"] and item.posted != h["posted"]
        )
        reposts = h["reposts"] + int(h["last"] < away and changed)
        hosts = set(h["hosts"].split()) | ({host} if host else set())
        c.execute(
            "UPDATE history SET last = ?, url = ?, posted = CASE WHEN ? != '' THEN ? ELSE posted "
            "END, hosts = ?, reposts = ? WHERE key = ?",
            (today, url, item.posted, item.posted, " ".join(sorted(hosts)), reposts, key),
        )
        return reposts > 0 or len(hosts) > 1

    def history_flag(self, company: str, title: str) -> bool:
        """Has this company's job with this title been reposted (for Today)?"""
        with self._lock:
            h = self._conn.execute(
                "SELECT reposts, hosts FROM history WHERE key = ?",
                (dedupe_key(company, title),),
            ).fetchone()
        return bool(h) and (h["reposts"] > 0 or len(h["hosts"].split()) > 1)

    def _recheck_us(self) -> None:
        """Listings once marked not open to the US by an older, stricter rule."""
        with self._lock, self._conn as c:
            rows = c.execute("SELECT id, location FROM listings WHERE us_ok = 0").fetchall()
            fixed = [(r["id"],) for r in rows if open_to_us(r["location"])]
            c.executemany("UPDATE listings SET us_ok = 1 WHERE id = ?", fixed)

    def save(self, items: Iterable[Listing], today: str | None = None) -> tuple[int, int]:
        """Store a refresh. Returns (new, already known). The same job seen on two sites
        (same company and title) is kept once: from the company's own career page if it is
        there, otherwise from whichever site listed it first."""
        today = today or date.today().isoformat()
        new = known = 0
        with self._lock, self._conn as c:
            for item in items:
                url = normalize_url(item.url)
                item.agency = self.agencies.reason(url, item.company, item.description)
                item.visa, item.visa_note = _visa(item.title, item.description)
                item.reposted = self._history(c, item, url, today)
                same_title = dedupe_key(item.company, item.title)
                # A hiring system's own job id tells jobs with the same title apart (and one
                # job posted in several places is one job).
                key = f"id:{item.job_key}" if item.job_key else same_title
                row = c.execute("SELECT id, source FROM listings WHERE url = ?", (url,)).fetchone()
                if row is None and item.company:
                    row = c.execute(
                        "SELECT id, source FROM listings WHERE dedupe_key = ?", (key,)
                    ).fetchone()
                    if row is None and item.job_key:  # a job board's copy of it?
                        row = c.execute(
                            "SELECT id, source FROM listings WHERE dedupe_key = ? "
                            "AND source != 'portals'",
                            (same_title,),
                        ).fetchone()
                        if row is not None:
                            c.execute(
                                "UPDATE listings SET dedupe_key = ? WHERE id = ?", (key, row["id"])
                            )
                    if row is not None and item.source == "portals" and row["source"] != "portals":
                        # The company's own posting beats a job board's copy of it.
                        c.execute(
                            "UPDATE listings SET url = ?, source = 'portals', "
                            "visa = CASE WHEN length(?) > length(description) THEN ? ELSE visa "
                            "END, visa_note = CASE WHEN length(?) > length(description) THEN ? "
                            "ELSE visa_note END, description = "
                            "CASE WHEN length(?) > length(description) THEN ? ELSE description "
                            "END WHERE id = ? AND NOT EXISTS "
                            "(SELECT 1 FROM listings WHERE url = ?)",
                            (
                                url,
                                item.description,
                                item.visa,
                                item.description,
                                item.visa_note,
                                item.description,
                                item.description,
                                row["id"],
                                url,
                            ),
                        )
                if row is not None:
                    c.execute(
                        "UPDATE listings SET seen = ?, posted = CASE WHEN ? != '' THEN ? "
                        "ELSE posted END, software = ?, excluded = ?, reposted = ? WHERE id = ?",
                        (
                            today,
                            item.posted,
                            item.posted,
                            int(item.software),
                            item.excluded,
                            int(item.reposted),
                            row["id"],
                        ),
                    )
                    self._more_text(c, row["id"], item)
                    known += 1
                    continue
                values = {
                    **{k: getattr(item, k) for k in COLUMNS if hasattr(item, k)},
                    "url": url,
                    "dedupe_key": key,
                    "remote": None if item.remote is None else int(item.remote),
                    "contract": int(item.contract),
                    "us_ok": int(item.us_ok),
                    "software": int(item.software),
                    "reposted": int(item.reposted),
                    "evergreen": int(item.evergreen),
                    "match": self.matcher.score(item.title, item.description)
                    if self.matcher
                    else None,
                    "description": item.description[:60_000],
                    "found": today,
                    "seen": today,
                }
                c.execute(
                    f"INSERT INTO listings ({', '.join(COLUMNS)}) "
                    f"VALUES ({', '.join('?' * len(COLUMNS))})",
                    [values[k] for k in COLUMNS],
                )
                new += 1
            oldest = (date.fromisoformat(today) - timedelta(days=KEEP_DAYS)).isoformat()
            c.execute("DELETE FROM listings WHERE seen < ?", (oldest,))
            year = (date.fromisoformat(today) - timedelta(days=365)).isoformat()
            c.execute("DELETE FROM history WHERE last < ?", (year,))
        return new, known

    def _more_text(self, c: sqlite3.Connection, listing_id: int, item: Listing) -> None:
        """A listing seen again with more text than stored (a detail page read this time):
        keep the fuller version, and what it says about the job."""
        got = c.execute(
            "SELECT length(description) FROM listings WHERE id = ?", (listing_id,)
        ).fetchone()
        if not got or len(item.description) <= (got[0] or 0):
            return
        c.execute(
            "UPDATE listings SET description = ?, location = ?, job_type = ?, remote = ?, "
            "contract = ?, us_ok = ?, workplace = ?, kinds = ?, level = ?, pay_value = ?, "
            "agency = ?, visa = ?, visa_note = ?, match = ? WHERE id = ?",
            (
                item.description[:60_000], item.location, item.job_type,
                None if item.remote is None else int(item.remote), int(item.contract),
                int(item.us_ok), item.workplace, item.kinds, item.level, item.pay_value,
                item.agency, item.visa, item.visa_note,
                self.matcher.score(item.title, item.description) if self.matcher else None,
                listing_id,
            ),
        )  # fmt: skip

    # --- search (Explore's page asks for 50 at a time) ----------------------------------

    def search(
        self,
        f: Filters,
        *,
        on_board: dict[str, int] | None = None,
        offset: int = 0,
        limit: int = 50,
        today: date | None = None,
        known: Iterable[str] = (),
        filed: Iterable[str] = (),
    ) -> dict[str, Any]:
        """One page of listings matching f, the total, and how many each filter option
        would show (with the other filters applied). `known`: the companies (as written on
        listings) where you know someone, for the "I know someone there" filter."""
        on_board = on_board or {}
        today = today or date.today()
        with self._lock:
            c = self._conn
            c.execute("CREATE TEMP TABLE IF NOT EXISTS board_urls (url TEXT PRIMARY KEY)")
            c.execute("DELETE FROM temp.board_urls")
            c.executemany(
                "INSERT OR IGNORE INTO temp.board_urls VALUES (?)",
                [(normalize_url(u),) for u in on_board],
            )
            c.execute("CREATE TEMP TABLE IF NOT EXISTS known_companies (name TEXT PRIMARY KEY)")
            c.execute("DELETE FROM temp.known_companies")
            c.executemany(
                "INSERT OR IGNORE INTO temp.known_companies VALUES (?)", [(n,) for n in known]
            )
            c.execute("CREATE TEMP TABLE IF NOT EXISTS h1b_companies (name TEXT PRIMARY KEY)")
            c.execute("DELETE FROM temp.h1b_companies")
            c.executemany(
                "INSERT OR IGNORE INTO temp.h1b_companies VALUES (?)", [(n,) for n in filed]
            )
            # Close the transaction those writes opened: left open, this connection would
            # keep reading an old snapshot and never see listings another process saved.
            c.commit()
            parts = f.where(today)
            where, args = _join(parts.values())
            total = c.execute(f"SELECT count(*) FROM listings WHERE {where}", args).fetchone()[0]
            order = {
                "match": "match IS NULL, match DESC, age DESC, id DESC",
                "pay": "pay_value IS NULL, pay_value DESC, age DESC, id DESC",
            }.get(f.sort, "age DESC, id DESC")
            old = _old_since(today)
            rows = c.execute(
                "SELECT id, url, source, title, company, location, remote, contract, us_ok, "
                "software, excluded, workplace, kinds, level, match, job_type, salary, posted, "
                "found, search, length(description) AS text_len, agency, reposted, evergreen, "
                "visa, visa_note, terms, "
                "(COALESCE(NULLIF(posted, ''), found) < ? OR found < ?) AS old, "
                f"COALESCE(NULLIF(posted, ''), found) AS age FROM listings WHERE {where} "
                f"ORDER BY {order} LIMIT ? OFFSET ?",
                [old, old, *args, max(1, min(limit, 200)), max(0, offset)],
            ).fetchall()
            facets = self._facets(f, parts, today)
        items = []
        for r in rows:
            item = dict(r)
            item.pop("age")
            item["kinds"] = item["kinds"].split()
            item["visa"] = item["visa"].split()
            item["terms"] = item["terms"].split()
            item["job_id"] = on_board.get(item["url"])
            item["ghost"] = [
                name
                for name, on in (
                    ("Reposted", item.pop("reposted")),
                    ("Old", item.pop("old")),
                    ("Possibly evergreen", item.pop("evergreen")),
                )
                if on
            ]
            items.append(item)
        if on_board:  # board urls may be stored un-normalized: match both ways
            norm = {normalize_url(u): i for u, i in on_board.items()}
            for item in items:
                item["job_id"] = item["job_id"] or norm.get(item["url"])
        return {"total": total, "items": items, "facets": facets, "offset": offset}

    def _facets(self, f: Filters, parts: dict[str, Any], today: date) -> dict[str, Any]:
        c = self._conn

        def without(*names: str) -> tuple[str, list[Any]]:
            return _join(v for k, v in parts.items() if k not in names)

        out: dict[str, Any] = {}
        for name, values in (("workplace", ranking.WORKPLACES), ("level", ranking.LEVELS)):
            where, args = without(name)
            got = dict(
                c.execute(
                    f"SELECT {name}, count(*) FROM listings WHERE {where} GROUP BY {name}", args
                ).fetchall()
            )
            out[name] = {**{v: got.get(v, 0) for v in values}, "none": got.get("", 0)}
        where, args = without("source")
        out["source"] = dict(
            c.execute(
                f"SELECT source, count(*) FROM listings WHERE {where} GROUP BY source", args
            ).fetchall()
        )
        where, args = without("kind")
        sums = ", ".join(f"SUM(kinds LIKE '% {k} %')" for k in ranking.KINDS)
        counts = c.execute(f"SELECT {sums} FROM listings WHERE {where}", args).fetchone()
        out["kind"] = {k: counts[i] or 0 for i, k in enumerate(ranking.KINDS)}
        where, args = without("term")
        terms = term_choices(today)
        sums = ", ".join(f"SUM(terms LIKE '% {t} %')" for t in terms)
        counts = c.execute(f"SELECT {sums} FROM listings WHERE {where}", args).fetchone()
        out["term"] = {t: counts[i] or 0 for i, t in enumerate(terms)}
        where, args = without("days")
        days = [1, 3, 7, 14]
        since = [(today - timedelta(days=d)).isoformat() for d in days]
        sums = ", ".join(f"SUM(COALESCE(NULLIF(posted, ''), found) >= '{d}')" for d in since)
        counts = c.execute(f"SELECT count(*), {sums} FROM listings WHERE {where}", args).fetchone()
        out["days"] = {"0": counts[0], **{str(d): counts[i + 1] or 0 for i, d in enumerate(days)}}
        for name, test in (
            ("pay", "salary != ''"),
            ("us", "us_ok = 1"),
            ("software", "software = 1"),
            ("hide_excluded", "excluded = ''"),
            ("hide_board", "url NOT IN (SELECT url FROM temp.board_urls)"),
            ("hide_agency", "agency = ''"),
            ("hide_ghost", _NOT_GHOST.replace("?", f"'{_old_since(today)}'")),
            ("hide_no_sponsor", _VISA_OK),
            ("sponsors", "visa LIKE '% sponsors %'"),
            ("know_someone", _KNOWN),
            ("has_h1b", _FILED),
        ):
            where, args = without(name)
            out[name] = (
                c.execute(f"SELECT SUM({test}) FROM listings WHERE {where}", args).fetchone()[0]
                or 0
            )
        where, args = without("company")
        out["company"] = [
            [r[0], r[1]]
            for r in c.execute(
                f"SELECT company, count(*) AS n FROM listings WHERE {where} AND company != '' "
                "GROUP BY company COLLATE NOCASE ORDER BY n DESC, company LIMIT 15",
                args,
            ).fetchall()
        ]
        return out

    def log_refresh(self, summary: str) -> None:
        with self._lock, self._conn as c:
            c.execute(
                "INSERT INTO refreshes VALUES (?, ?)",
                (datetime.now().isoformat(timespec="seconds"), summary),
            )

    def last_refresh(self) -> dict[str, str] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT at, summary FROM refreshes ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def rows(self) -> list[dict[str, Any]]:
        """Everything except descriptions, for the page to filter instantly."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, url, source, title, company, location, remote, contract, us_ok, "
                "software, excluded, job_type, salary, posted, search, found, "
                "length(description) AS text_len "
                "FROM listings ORDER BY COALESCE(NULLIF(posted, ''), found) DESC, id DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def get(self, listing_id: int) -> Listing | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM listings WHERE id = ?", (listing_id,)
            ).fetchone()
        if row is None:
            return None
        data = dict(row)
        data.pop("dedupe_key")
        data["remote"] = None if data["remote"] is None else bool(data["remote"])
        data["contract"] = bool(data["contract"])
        data["us_ok"] = bool(data["us_ok"])
        data["software"] = bool(data["software"])
        return Listing(**data)

    # --- company career pages (see discover.py) ----------------------------------------

    def companies(
        self, *, ignored: bool = False, inactive: bool = False, oldest_first: bool = False
    ) -> list[dict[str, Any]]:
        """Watched career pages that are read on a refresh. ignored=True adds the ones you
        removed, inactive=True the ones that failed 3 runs in a row. oldest_first: the ones
        not checked for longest come first (never-checked ones before all)."""
        where = []
        if not ignored:
            where.append("ignored = 0")
        if not inactive:
            where.append("status = 'active'")
        sql = "SELECT * FROM companies" + (f" WHERE {' AND '.join(where)}" if where else "")
        order = "checked, added, rowid" if oldest_first else "name COLLATE NOCASE"
        with self._lock:
            rows = self._conn.execute(f"{sql} ORDER BY {order}").fetchall()
        return [dict(r) for r in rows]

    def watch(self, portal: str, slug: str, name: str, via: str, today: str | None = None) -> bool:
        """Start reading a career page. Returns False if it was already watched, or if you
        removed it before and this isn't you adding it back."""
        today = today or date.today().isoformat()
        with self._lock, self._conn as c:
            row = c.execute(
                "SELECT ignored, status FROM companies WHERE portal = ? AND slug = ?",
                (portal, slug),
            ).fetchone()
            if row is None:
                c.execute(
                    "INSERT INTO companies (portal, slug, name, via, added) VALUES (?, ?, ?, ?, ?)",
                    (portal, slug, name, via, today),
                )
                return True
            if via == "you" and (row["ignored"] or row["status"] != "active"):
                c.execute(
                    "UPDATE companies SET ignored = 0, status = 'active', misses = 0, via = ?, "
                    "name = ? WHERE portal = ? AND slug = ?",
                    (via, name, portal, slug),
                )
                return True
            return False

    def ignore(self, portal: str, slug: str) -> bool:
        with self._lock, self._conn as c:
            n = c.execute(
                "UPDATE companies SET ignored = 1 WHERE portal = ? AND slug = ?", (portal, slug)
            ).rowcount
        return n > 0

    def checked(
        self, portal: str, slug: str, jobs: int | None, *, soft: bool = False, at: str = ""
    ) -> None:
        """A company's page was read (jobs = how many) or failed (jobs None). Three failed
        runs in a row (an error or 404) make it inactive; a rate limit (soft) isn't one."""
        at = at or datetime.now().isoformat(timespec="seconds")
        with self._lock, self._conn as c:
            if jobs is not None:
                c.execute(
                    "UPDATE companies SET checked = ?, jobs = ?, misses = 0, status = 'active' "
                    "WHERE portal = ? AND slug = ?",
                    (at, jobs, portal, slug),
                )
            elif soft:
                c.execute(
                    "UPDATE companies SET checked = ? WHERE portal = ? AND slug = ?",
                    (at, portal, slug),
                )
            else:
                c.execute(
                    "UPDATE companies SET checked = ?, misses = misses + 1, status = CASE WHEN "
                    f"misses + 1 >= {INACTIVE_AFTER} THEN 'inactive' ELSE status END "
                    "WHERE portal = ? AND slug = ?",
                    (at, portal, slug),
                )

    def probed_since(self, oldest: str) -> set[str]:
        """Names (and links) tried on or after this day."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT name FROM probes WHERE checked >= ?", (oldest,)
            ).fetchall()
        return {r["name"] for r in rows}

    def record_probe(self, name: str, result: str, today: str | None = None) -> None:
        with self._lock, self._conn as c:
            c.execute(
                "INSERT OR REPLACE INTO probes VALUES (?, ?, ?)",
                (name, today or date.today().isoformat(), result),
            )

    # --- company ids from Common Crawl, waiting to be checked (see crawl.py) ------------

    def queue_seeds(self, ids: Iterable[tuple[str, str]], today: str | None = None) -> int:
        """Queue company ids not seen before. Returns how many were new."""
        today = today or date.today().isoformat()
        new = 0
        with self._lock, self._conn as c:
            for portal, slug in ids:
                known = c.execute(
                    "SELECT 1 FROM companies WHERE portal = ? AND slug = ?", (portal, slug)
                ).fetchone()
                if known:
                    continue
                new += c.execute(
                    "INSERT OR IGNORE INTO seeds (portal, slug, added) VALUES (?, ?, ?)",
                    (portal, slug, today),
                ).rowcount
        return new

    def _pending_sql(self) -> str:
        return (
            "FROM seeds s WHERE s.checked = '' AND NOT EXISTS (SELECT 1 FROM companies c "
            "WHERE c.portal = s.portal AND c.slug = s.slug)"
        )

    def pending_seeds(self, limit: int) -> list[tuple[str, str]]:
        """Queued ids to check, a mix of every system (oldest first within each)."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT portal, slug, ROW_NUMBER() OVER (PARTITION BY portal ORDER BY added, "
                f"rowid) AS n {self._pending_sql()} ORDER BY n, portal LIMIT ?",
                (max(0, limit),),
            ).fetchall()
        return [(r["portal"], r["slug"]) for r in rows]

    def pending_seeds_count(self) -> int:
        with self._lock:
            return int(self._conn.execute(f"SELECT count(*) {self._pending_sql()}").fetchone()[0])

    def seed_checked(self, portal: str, slug: str, today: str | None = None) -> None:
        with self._lock, self._conn as c:
            c.execute(
                "UPDATE seeds SET checked = ? WHERE portal = ? AND slug = ?",
                (today or date.today().isoformat(), portal, slug),
            )

    def get_meta(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self._conn as c:
            c.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))

    def count(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT count(*) FROM listings").fetchone()[0])

    def title_counts(self, titles: Iterable[str]) -> dict[str, int]:
        """How many listings have each of these titles (its words, in order) in their title."""
        out = {}
        with self._lock:
            for t in titles:
                q = title_phrase(t)
                out[t] = int(self._conn.execute(
                    "SELECT count(*) FROM listings_fts WHERE listings_fts MATCH ?", (q,)
                ).fetchone()[0]) if q else 0  # fmt: skip
        return out

    def title_count_any(self, titles: Iterable[str]) -> int:
        """How many listings have any of these titles in their title."""
        qs = [q for q in map(title_phrase, titles) if q]
        if not qs:
            return 0
        with self._lock:
            return int(self._conn.execute(
                "SELECT count(*) FROM listings_fts WHERE listings_fts MATCH ?",
                (" OR ".join(f"({q})" for q in qs),),
            ).fetchone()[0])  # fmt: skip

    def max_id(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COALESCE(max(id), 0) FROM listings").fetchone()
            return int(row[0])

    def touch(self, urls: Iterable[str], today: str | None = None) -> None:
        """These listings are still up (their site lists them): keep them another while."""
        day = today or date.today().isoformat()
        norm = [normalize_url(u) for u in urls]
        with self._lock, self._conn as c:
            for i in range(0, len(norm), 500):
                part = norm[i : i + 500]
                c.execute(
                    f"UPDATE listings SET seen = ? WHERE url IN ({','.join('?' * len(part))})",
                    [day, *part],
                )

    def has_text(self, url: str) -> bool:
        """Stored with its text: its detail page needn't be read again."""
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM listings WHERE url = ? AND description != ''",
                (normalize_url(url),),
            ).fetchone()
        return row is not None

    def has_url(self, url: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM listings WHERE url = ?", (normalize_url(url),)
            ).fetchone()
        return row is not None

    def company_names(self) -> list[str]:
        """Companies in Explore, most recently found first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT company FROM listings WHERE company != '' GROUP BY company "
                "ORDER BY MAX(found) DESC, MAX(id) DESC"
            ).fetchall()
        return [r["company"] for r in rows]

    def ats_texts(self) -> list[tuple[str, str]]:
        """(company, links + text) for listings that mention a hiring system's address."""
        hosts = discover.ATS_HOSTS
        where = " OR ".join(
            "instr(url, ?) OR instr(apply_url, ?) OR instr(description, ?)" for _ in hosts
        )
        with self._lock:
            rows = self._conn.execute(
                f"SELECT company, url, apply_url, description FROM listings WHERE {where}",
                [h for h in hosts for _ in (0, 1, 2)],
            ).fetchall()
        return [(r["company"], f"{r['url']}\n{r['apply_url']}\n{r['description']}") for r in rows]


def _join(parts: Iterable[tuple[str, list[Any]]]) -> tuple[str, list[Any]]:
    sql: list[str] = []
    args: list[Any] = []
    for clause, values in parts:
        sql.append(f"({clause})")
        args += values
    return (" AND ".join(sql) or "1"), args


_KNOWN = "company IN (SELECT name FROM temp.known_companies)"
_FILED = "company IN (SELECT name FROM temp.h1b_companies)"
_VISA_OK = " AND ".join(f"visa NOT LIKE '% {t} %'" for t in signals.VISA_BLOCKS)


def _visa(title: str, text: str | None) -> tuple[str, str]:
    """(" no-sponsor clearance ", the words) for the visa column: spaces around each tag."""
    tags, note = signals.visa(title or "", text or "")
    return f" {' '.join(tags)} " if tags else " ", note


_NOT_GHOST = (
    "reposted = 0 AND evergreen = 0 AND COALESCE(NULLIF(posted, ''), found) >= ? AND found >= ?"
)


def _old_since(today: date) -> str:
    return (today - timedelta(days=signals.OLD_DAYS)).isoformat()


_IN_TITLE = re.compile(r'title:\s*"([^"]*)"?', re.I)


def title_phrase(title: str) -> str:
    """An FTS5 query for listings with these words, in this order, in their title; the last
    word may go on ('Data Scientist' finds Data Scientists)."""
    words = re.findall(r"[\w+#.]+", title.lower())[:8]
    if not words:
        return ""
    last = words[-1]
    words[-1] = last[:-1] if len(last) > 3 and last.endswith("s") else last
    return 'title : "' + " ".join(w.replace('"', "") for w in words) + '" *'


def _fts_query(text: str) -> str:
    """What you typed, as an FTS5 query: every word must appear (as a word start), so
    'pyth djan' finds Python Django. Quotes keep symbols like C# or .NET literal.
    title:"Data Scientist" asks for those words together in the title."""
    parts = [q for q in (title_phrase(m.group(1)) for m in _IN_TITLE.finditer(text)) if q]
    words = re.findall(r"[\w+#.]+", _IN_TITLE.sub(" ", text).lower())
    parts += ['"' + w.replace('"', "") + '"*' for w in words]
    return " AND ".join(parts[:12])


@dataclass(slots=True)
class Filters:
    """What you picked on Explore's page. Nothing is on unless you pick it."""

    q: str = ""
    location: str = ""
    us: bool = False
    workplace: list[str] = field(default_factory=list)
    kind: list[str] = field(default_factory=list)
    level: list[str] = field(default_factory=list)
    term: list[str] = field(default_factory=list)  # internship terms: "summer-2027"
    days: int = 0
    pay: bool = False
    software: bool = False
    hide_excluded: bool = False
    hide_board: bool = False
    hide_agency: bool = False  # staffing agencies' listings
    hide_ghost: bool = False  # reposted, old (45+ days) or possibly evergreen
    hide_no_sponsor: bool = False  # says no sponsorship, US citizens only or a clearance
    sponsors: bool = False  # says it sponsors visas
    know_someone: bool = False  # a company where one of your contacts works
    has_h1b: bool = False  # the company filed H-1B LCAs or got approvals (h1b.py data)
    source: list[str] = field(default_factory=list)  # empty: every source
    company: str = ""
    hide_companies: list[str] = field(default_factory=list)
    sort: str = "newest"  # match, newest or pay
    since_id: int = 0  # only listings stored after this one (alerts; not from the page)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Filters:
        def words(value: Any, allowed: Iterable[str] | None = None) -> list[str]:
            items = value if isinstance(value, list) else str(value or "").split(",")
            out = [str(x).strip().lower() for x in items if str(x).strip()]
            return [x for x in out if allowed is None or x in allowed][:40]

        return cls(
            q=str(raw.get("q") or "")[:200],
            location=str(raw.get("location") or "")[:100],
            us=bool(raw.get("us")),
            workplace=words(raw.get("workplace"), (*ranking.WORKPLACES, "none")),
            kind=words(raw.get("kind"), ranking.KINDS),
            level=words(raw.get("level"), (*ranking.LEVELS, "none")),
            term=[t for t in words(raw.get("term")) if _TERM_KEY.fullmatch(t)],
            days=int(raw.get("days") or 0) if str(raw.get("days") or "0").isdigit() else 0,
            pay=bool(raw.get("pay")),
            software=bool(raw.get("software")),
            hide_excluded=bool(raw.get("hide_excluded")),
            hide_board=bool(raw.get("hide_board")),
            hide_agency=bool(raw.get("hide_agency")),
            hide_ghost=bool(raw.get("hide_ghost")),
            hide_no_sponsor=bool(raw.get("hide_no_sponsor")),
            sponsors=bool(raw.get("sponsors")),
            know_someone=bool(raw.get("know_someone")),
            has_h1b=bool(raw.get("has_h1b")),
            source=words(raw.get("source")),
            company=str(raw.get("company") or "")[:100],
            hide_companies=words(raw.get("hide_companies")),
            sort=str(raw.get("sort") or "newest") if raw.get("sort") in ("match", "pay") else
            "newest",
        )  # fmt: skip

    def where(self, today: date) -> dict[str, tuple[str, list[Any]]]:
        """One SQL condition per filter, by name (so counts can leave one out)."""
        out: dict[str, tuple[str, list[Any]]] = {}
        query = _fts_query(self.q)
        if query:
            out["q"] = (
                "id IN (SELECT rowid FROM listings_fts WHERE listings_fts MATCH ?)",
                [query],
            )
        if self.location.strip():
            out["location"] = ("location LIKE ?", [f"%{self.location.strip()}%"])
        if self.us:
            out["us"] = ("us_ok = 1", [])
        if self.workplace:
            vals = ["" if w == "none" else w for w in self.workplace]
            out["workplace"] = (f"workplace IN ({','.join('?' * len(vals))})", vals)
        if self.kind:
            out["kind"] = (" OR ".join("kinds LIKE ?" for _ in self.kind),
                           [f"% {k} %" for k in self.kind])  # fmt: skip
        if self.term:
            out["term"] = (" OR ".join("terms LIKE ?" for _ in self.term),
                           [f"% {t} %" for t in self.term])  # fmt: skip
        if self.level:
            vals = ["" if v == "none" else v for v in self.level]
            out["level"] = (f"level IN ({','.join('?' * len(vals))})", vals)
        if self.days:
            since = (today - timedelta(days=self.days)).isoformat()
            out["days"] = ("COALESCE(NULLIF(posted, ''), found) >= ?", [since])
        if self.pay:
            out["pay"] = ("salary != ''", [])
        if self.software:
            out["software"] = ("software = 1", [])
        if self.hide_excluded:
            out["hide_excluded"] = ("excluded = ''", [])
        if self.hide_board:
            out["hide_board"] = ("url NOT IN (SELECT url FROM temp.board_urls)", [])
        if self.since_id:
            out["since_id"] = ("id > ?", [self.since_id])
        if self.hide_agency:
            out["hide_agency"] = ("agency = ''", [])
        if self.hide_ghost:
            out["hide_ghost"] = (_NOT_GHOST, [_old_since(today)] * 2)
        if self.hide_no_sponsor:
            out["hide_no_sponsor"] = (_VISA_OK, [])
        if self.sponsors:
            out["sponsors"] = ("visa LIKE '% sponsors %'", [])
        if self.know_someone:
            out["know_someone"] = (_KNOWN, [])
        if self.has_h1b:
            out["has_h1b"] = (_FILED, [])
        if self.source:
            out["source"] = (f"source IN ({','.join('?' * len(self.source))})", self.source)
        if self.company.strip():
            out["company"] = ("company LIKE ?", [f"%{self.company.strip()}%"])
        if self.hide_companies:
            out["hide_companies"] = (
                " AND ".join("company NOT LIKE ?" for _ in self.hide_companies),
                [f"%{c}%" for c in self.hide_companies],
            )
        return out


_TERM_KEY = re.compile(r"(spring|summer|fall|winter)-20\d\d")


def your_resume(cfg: Config) -> dict[str, Any] | None:
    """Your master resume, or None if there isn't one (yet)."""
    from jobhunt.resume import load_master

    try:
        return load_master(cfg.resume_json)
    except (FileNotFoundError, ValueError, OSError):
        return None


def store_path(cfg: Config) -> Path:
    return cfg.root / "explore.db"


# --- a refresh -------------------------------------------------------------------------


@dataclass(slots=True)
class RefreshReport:
    per_source: dict[str, int] = field(default_factory=dict)
    new: int = 0
    known: int = 0
    hidden: int = 0
    adzuna_calls: int = 0
    discovered: list[str] = field(default_factory=list)  # companies found by links or names
    from_crawl: dict[str, int] = field(default_factory=dict)  # Common Crawl: system -> count
    portals_left: int = 0  # career pages not read this time (time budget): read first next time
    errors: list[str] = field(default_factory=list)

    def text(self) -> str:
        got = ", ".join(f"{SOURCES[s]} {n}" for s, n in self.per_source.items())
        parts = [
            f"{self.new} new listings ({self.known} duplicates or seen before)",
            f"from {got or 'none'}",
        ]
        if self.hidden:
            parts.append(
                f"{self.hidden} match your excluded titles/companies (a filter on the page)"
            )
        if self.adzuna_calls:
            parts.append(f"{self.adzuna_calls} Adzuna call(s) used")
        total = len(self.discovered) + sum(self.from_crawl.values())
        if total:
            named = self.discovered[:8]
            if len(self.discovered) > 8:
                named.append(f"{len(self.discovered) - 8} more")
            named += [f"{n} from Common Crawl ({p})" for p, n in self.from_crawl.items() if n]
            parts.append(f"found {total} new company career page(s): {', '.join(named)}")
        if self.portals_left:
            parts.append(f"{self.portals_left} career page(s) left for the next refresh")
        return "; ".join(parts) + "."


BIG_LIST = 120_000_000  # bytes: a big company's whole job list with texts (Anduril: 30+ MB)


def _fetch_big(url: str, data: dict[str, Any] | None = None) -> str:
    if data is not None:  # Workday's job list is a POST
        return fetch_api(url, data, limit=BIG_LIST)
    return fetch_html(url, limit=BIG_LIST)


def _find_more(
    cfg: Config,
    store: ListingStore,
    fetch: Fetch,
    board: list[Job],
    batches: list[tuple[str, list[Listing]]],
    report: RefreshReport,
    portal_items: list[Listing],
    errors: list[str],
    deadline: float,
    wanted_now: sources_mod.Wanted,
    say: Say,
) -> bool:
    """Look for more company career pages (links in listings, names you've seen, Common
    Crawl's queue) and read the new ones. Returns whether any were found."""
    say("Looking for more company career pages...")
    found = discover.discover(
        store,
        names=[
            *(j.company or "" for j in board),
            *(i.company for _, items in batches for i in items),
            *store.company_names(),
        ],
        texts=[
            *((j.company or "", f"{j.url}\n{j.description or ''}") for j in board),
            *(
                (i.company, f"{i.url}\n{i.apply_url}\n{i.description}")
                for _, items in batches
                for i in items
            ),
            *store.ats_texts(),
        ],
        fetch=discover.polite(fetch),
        skip_companies=cfg.exclude_companies,
        known_entries=cfg.companies,
    )
    report.discovered = [f.label() for f in found.found]
    if found.found:
        say(f"Reading the {len(found.found)} new career page(s)...")
        new = [f.entry for f in found.found]
        got, left = read_portals(
            new, store, discover.polite(fetch), errors, deadline=deadline, wanted=wanted_now
        )
        portal_items += got
        report.portals_left += left
    if store.pending_seeds_count() and time.monotonic() < deadline:
        seeds = crawl.SeedReport()
        crawl.verify(store, discover.polite(fetch), seeds, limit=SEEDS_PER_REFRESH, say=say)
        report.from_crawl = {p: n for p, n in seeds.found.items() if n}
    return bool(found.found)


def refresh(
    cfg: Config,
    store: ListingStore,
    *,
    fetch: Fetch | None = None,
    use_adzuna: bool = False,
    adzuna_calls: int = 0,
    sources: Iterable[str] | None = None,
    board_jobs: Iterable[Job] = (),
    budget: float = BUDGET_SECONDS,
    say: Say = lambda _m: None,
    scrape: search.Scraper | None = None,
    indeed: bool = True,
    linkedin: bool = False,
    find_more: bool = True,
) -> RefreshReport:
    """Read the sources, look for new company career pages (from links in listings and the
    names of companies you've seen), read every watched career page, and store it all.
    Indeed is read unless `indeed` is False, LinkedIn only when `linkedin` is True (it is
    slow and blocks quickly). With a fake `fetch` and no `scrape` (tests), neither is."""
    use_jobspy = scrape is not None or fetch is None
    fetch = fetch or _fetch_big
    report = RefreshReport()
    store.use_resume(your_resume(cfg))  # new listings get a match score
    store.use_agencies(signals.load_agencies(cfg.root))
    picked = [*(["indeed"] if indeed else []), *(["linkedin"] if linkedin else [])]
    wanted = list(sources) if sources is not None else [*FREE, *picked, "portals"]
    batches: list[tuple[str, list[Listing]]] = []
    for name in wanted:
        if name not in FREE:
            continue
        say(f"Reading {SOURCES[name]}...")
        try:
            batches.append((name, FREE[name](cfg, fetch)))
        except (PostingError, ValueError, KeyError) as exc:
            report.errors.append(f"{SOURCES[name]}: {exc}")
    for name in [n for n in wanted if n in JOBSPY] if use_jobspy else []:
        slow = " (slowly: a few seconds between searches)" if name == "linkedin" else ""
        say(f"Reading {SOURCES[name]}{slow}...")
        batches.append((name, jobspy_listings(cfg, name, scrape, report.errors)))
    if use_adzuna and adzuna_calls > 0:
        say("Reading Adzuna...")
        try:
            got, made = adzuna(cfg, fetch, max_calls=adzuna_calls, say=say)
            batches.append(("adzuna", got))
            report.adzuna_calls = made
        except (PostingError, ValueError) as exc:
            report.errors.append(f"Adzuna: {exc}")
    if "portals" in wanted:
        # The pages you already watch come first, so looking for new ones can't use up
        # what a site allows before they are read.
        errors: list[str] = []
        deadline = time.monotonic() + budget
        wanted_now = sources_mod.wanted_from(cfg)  # Workday searches for your topic words
        before = watched_boards(cfg, store)
        portal_items: list[Listing] = []
        if before:
            say(f"Reading {SOURCES['portals']} ({len(before)})...")
            got, report.portals_left = read_portals(
                before, store, discover.polite(fetch), errors, deadline=deadline, wanted=wanted_now
            )
            portal_items += got
        board = list(board_jobs)
        found_any = False
        if find_more:  # the light alerts check reads only what you already watch
            found_any = _find_more(
                cfg, store, fetch, board, batches, report, portal_items, errors, deadline,
                wanted_now, say,
            )  # fmt: skip
        if before or found_any:
            batches.append(("portals", portal_items))
        report.errors += [f"{SOURCES['portals']}: {e}" for e in errors]
    # Nothing is dropped here: every listing is stored with flags (software role? would your
    # title/company rules skip it?) and you choose the filters on the page.
    keep: list[Listing] = []
    rules = _rules_only(cfg)
    for name, items in batches:
        count = 0
        for item in items:
            if not item.url.startswith(("https://", "http://")) or not item.title:
                continue
            item = _flag(_finish(item), rules)
            report.hidden += bool(item.excluded)
            keep.append(item)
            count += 1
        report.per_source[name] = count
    report.new, report.known = store.save(keep)
    store.log_refresh(report.text())
    return report


def add_found(cfg: Config, store: ListingStore, items: Iterable[Listing]) -> tuple[int, int, int]:
    """Listings found elsewhere (job links in alert emails, a results page you sent), stored
    with the same flags as on a refresh. Returns (new, known, how many your title/company
    rules would skip)."""
    rules = _rules_only(cfg)
    keep: list[Listing] = []
    hidden = 0
    for item in items:
        if not item.url.startswith(("https://", "http://")) or not item.title:
            continue
        item = _flag(_finish(item), rules)
        hidden += bool(item.excluded)
        keep.append(item)
    new, known = store.save(keep)
    return new, known, hidden


def _flag(item: Listing, rules: Config) -> Listing:
    item.software = bool(SOFTWARE.search(item.title))
    item.excluded = drop_without_description(drop_reason(item.as_job(), None, rules)) or ""
    return item


def wanted(row: dict[str, Any], cfg: Config) -> bool:
    """A listing that fits your settings (remote_only, job_type, your title/company rules):
    what the morning run and Today count. The page itself filters only as you choose."""
    if row.get("excluded"):
        return False
    if cfg.remote_only and not row.get("remote"):
        return False
    return not (cfg.job_type == "contract" and not row.get("contract"))


def _rules_only(cfg: Config) -> Config:
    """Your title/company exclusions only (descriptions may be missing here)."""
    from dataclasses import replace

    return replace(cfg, remote_only=False, job_type="", min_salary=0)


def drop_without_description(reason: str | None) -> str | None:
    return None if reason == "no description" else reason
