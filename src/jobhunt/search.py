"""Find jobs with JobSpy and drop the ones that clearly don't fit before any AI sees them."""

from __future__ import annotations

import contextlib
import logging
import math
import random
import re
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from jobhunt.config import Config
from jobhunt.db import Job

log = logging.getLogger(__name__)

Scraper = Callable[..., Any]  # jobspy.scrape_jobs, or a fake in tests


# LinkedIn (through JobSpy, no login): it blocks quickly, so it is asked little and slowly.
LINKEDIN_SEARCHES = 8  # most LinkedIn searches (term x location) in one run
LINKEDIN_RESULTS = 50  # most results per LinkedIn search
LINKEDIN_PAUSE = (3.0, 6.0)  # seconds between LinkedIn searches, at random
LINKEDIN_BLOCKED = "LinkedIn says too many requests, try again later"


@dataclass(slots=True)
class SearchReport:
    found: int = 0
    kept: list[Job] = field(default_factory=list)
    dropped: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    seen_urls: set[str] = field(default_factory=set)  # the same job from two searches


def _clean(value: Any) -> Any:
    """pandas gives NaN/NaT for missing values."""
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    if str(value) in ("nan", "NaT", "None", ""):
        return None
    return value


def format_salary(row: Mapping[str, Any]) -> tuple[str | None, float | None]:
    """('$90,000-$120,000 a year', 90000.0) — the number is the yearly minimum."""
    lo, hi = _clean(row.get("min_amount")), _clean(row.get("max_amount"))
    if lo is None and hi is None:
        return None, None
    currency = _clean(row.get("currency")) or "USD"
    sign = "$" if currency == "USD" else f"{currency} "
    interval = str(_clean(row.get("interval")) or "yearly")
    amounts = [f"{sign}{float(v):,.0f}" for v in (lo, hi) if v is not None]
    text = "-".join(dict.fromkeys(amounts)) + f" {interval}"
    per_year = {"yearly": 1, "monthly": 12, "weekly": 52, "daily": 260, "hourly": 2080}
    yearly = float(lo if lo is not None else hi) * per_year.get(interval, 1)
    return text, yearly


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9+#]+", text.lower()))


CONTRACT = re.compile(
    r"\b(contract|contractor|contract[\s-]to[\s-]hire|c2c|corp[\s-]to[\s-]corp|1099|freelance)\b",
    re.IGNORECASE,
)
REMOTE = re.compile(r"\b(remote|work from home|wfh|telecommute)\b", re.IGNORECASE)
REMOTE_IN_TEXT = re.compile(
    r"\b(fully remote|100\s?% remote|remote (position|role|opportunity|job|work)|"
    r"work from home|remote[\s,(-]+(us|usa|united states))\b",
    re.IGNORECASE,
)
NOT_REMOTE = re.compile(r"\b(hybrid|on-?site|in[\s-]office|in[\s-]person)\b", re.IGNORECASE)


def is_remote(job: Job) -> bool:
    """Strict: the job board says remote, or the title/location does, and nothing says
    hybrid or on-site there. Otherwise the description must say it plainly."""
    head = f"{job.title} {job.location or ''}"
    if NOT_REMOTE.search(head):
        return False
    if job.remote or REMOTE.search(head):
        return True
    text = job.description or ""
    return bool(REMOTE_IN_TEXT.search(text)) and not NOT_REMOTE.search(text)


def has_job_type(job: Job, wanted: str) -> bool:
    """The board's label decides when there is one; a contract in the title counts too.
    Unlabelled jobs count as contract only if the posting says so (contract, C2C, 1099...)."""
    labels = (job.job_type or "").lower().replace("-", "").replace(" ", "")
    if wanted != "contract":
        return wanted in labels
    if "contract" in labels or CONTRACT.search(job.title):
        return True
    return not labels and bool(CONTRACT.search(job.description or ""))


def drop_reason(job: Job, yearly_min: float | None, cfg: Config) -> str | None:
    title_words = _words(job.title)
    for word in cfg.exclude_title_words:
        if _words(word) and _words(word) <= title_words:
            return f"title has '{word}'"
    company = (job.company or "").lower()
    if any(c.lower() == company for c in cfg.exclude_companies):
        return "excluded company"
    if cfg.remote_only and not is_remote(job):
        return "not remote"
    if cfg.job_type and not has_job_type(job, cfg.job_type):
        return f"not {cfg.job_type}"
    if cfg.min_salary and yearly_min is not None and yearly_min < cfg.min_salary:
        return "pay below minimum"
    if not (job.description or "").strip():
        return "no description"
    return None


def row_to_job(row: Mapping[str, Any], search: str) -> tuple[Job, float | None]:
    salary, yearly = format_salary(row)
    posted = _clean(row.get("date_posted"))
    remote = _clean(row.get("is_remote"))
    job_type = _clean(row.get("job_type"))
    return (
        Job(
            url=str(row["job_url"]),
            url_direct=_clean(row.get("job_url_direct")),
            title=str(row["title"]).strip(),
            company=_clean(row.get("company")),
            location=_clean(row.get("location")),
            site=_clean(row.get("site")),
            remote=None if remote is None else bool(remote),
            job_type=str(job_type) if job_type is not None else None,
            salary=salary,
            date_posted=str(posted) if posted is not None else None,
            description=_clean(row.get("description")),
            search=search,
        ),
        yearly,
    )


class _Collect(logging.Handler):
    def __init__(self, into: list[str], label: str) -> None:
        super().__init__(logging.ERROR)  # warnings are per-job "skipping" noise
        self.into, self.label = into, label

    def emit(self, record: logging.LogRecord) -> None:
        site = record.name.rsplit(".", 1)[-1]  # loggers are named jobspy.<site>
        where = f"{self.label} ({site})" if site != "jobspy" else self.label
        self.into.append(f"{where}: {record.getMessage()}")


@contextlib.contextmanager
def _jobspy_messages(into: list[str], label: str) -> Iterator[None]:
    """JobSpy logs blocked sites (HTTP 429) instead of raising: put them in the report."""
    logger = logging.getLogger("jobspy")
    handler = _Collect(into, label)
    old_propagate = logger.propagate
    logger.addHandler(handler)
    logger.propagate = False
    try:
        yield
    finally:
        logger.removeHandler(handler)
        logger.propagate = old_propagate


def find_jobs(
    cfg: Config,
    scrape: Scraper | None = None,
    *,
    fetch: Callable[[str], str] | None = None,
    known: Callable[[str], bool] = lambda _u: False,
    say: Callable[[str], None] = lambda _m: None,
) -> SearchReport:
    """Search every source in your settings. `fetch` replaces web requests in tests."""
    from jobhunt import sources

    report = SearchReport()
    jobspy_sites = [s for s in cfg.sites if s not in ("dice", "linkedin")]
    if jobspy_sites:
        say(f"Searching {', '.join(jobspy_sites)}...")
        _search_jobspy(cfg, jobspy_sites, scrape, report)
    if "linkedin" in cfg.sites:
        say("Searching LinkedIn (slowly: it blocks quick searches)...")
        for row, label in linkedin_rows(
            cfg, scrape, report.errors, results=min(cfg.results_per_search, LINKEDIN_RESULTS)
        ):
            job, yearly = row_to_job(row, label)
            reason = linkedin_reason(job, cfg)
            if reason and job.url not in report.seen_urls:
                report.seen_urls.add(job.url)
                report.found += 1
                report.dropped[reason] = report.dropped.get(reason, 0) + 1
                continue
            _keep_or_drop(job, label, yearly, cfg, report)
    extra = {"fetch": fetch} if fetch else {}
    if "dice" in cfg.sites:
        say("Searching Dice...")
        for job, label in sources.dice_jobs(cfg, report.errors, known=known, **extra):
            _keep_or_drop(job, label, None, cfg, report)
    if cfg.companies:
        say(f"Checking {len(cfg.companies)} company career pages...")
        for job, label in sources.portal_jobs(cfg, report.errors, known=known, **extra):
            _keep_or_drop(job, label, None, cfg, report)
    return report


def _keep_or_drop(
    job: Job, label: str, yearly: float | None, cfg: Config, report: SearchReport
) -> None:
    if job.url in report.seen_urls:
        return
    report.seen_urls.add(job.url)
    report.found += 1
    job.search = label
    reason = drop_reason(job, yearly, cfg)
    if reason:
        report.dropped[reason] = report.dropped.get(reason, 0) + 1
    else:
        report.kept.append(job)


def _search_jobspy(
    cfg: Config, sites: list[str], scrape: Scraper | None, report: SearchReport
) -> None:
    if scrape is None:
        from jobspy import scrape_jobs as scrape  # slow import; only when searching

    for term in cfg.search_terms:
        for place in cfg.locations:
            label = f"{term} / {place}"
            try:
                with _jobspy_messages(report.errors, label):
                    frame = scrape(
                        site_name=sites,
                        search_term=term,
                        location=place,
                        is_remote=cfg.remote_only,
                        # Indeed and Glassdoor filter by all three
                        job_type=cfg.job_type or None,
                        results_wanted=cfg.results_per_search,
                        hours_old=cfg.hours_old,
                        country_indeed=cfg.country,
                        fetch_description=True,
                        description_format="markdown",
                        enforce_annual_salary=False,
                        verbose=0,  # errors only
                    )
            except Exception as exc:  # one blocked site shouldn't stop the rest
                report.errors.append(f"{label}: {exc}")
                continue
            for row in _rows(frame):
                job, yearly = row_to_job(row, label)
                _keep_or_drop(job, label, yearly, cfg, report)


def _rows(frame: Any) -> Iterable[Mapping[str, Any]]:
    if frame is None:
        return []
    if hasattr(frame, "to_dict"):
        return frame.to_dict("records")
    return frame


# --- LinkedIn ----------------------------------------------------------------------------


def linkedin_args(cfg: Config, term: str, place: str, results: int) -> dict[str, Any]:
    """One LinkedIn search. LinkedIn takes only one kind of filter at a time (age, Easy
    Apply, or job type with remote), and the JobSpy installed here applies only the age one
    there (it ignores job type and remote for LinkedIn), so: the age filter, never mixed.
    Remote, contract, US and age are then checked again with our own rules."""
    return {
        "site_name": ["linkedin"],
        "search_term": term,
        "location": place,
        "results_wanted": min(results, LINKEDIN_RESULTS),
        "hours_old": cfg.hours_old or None,
        "country_indeed": cfg.country,
        "fetch_description": True,  # the full text (one more page per job)
        "description_format": "markdown",
        "enforce_annual_salary": False,
        "verbose": 0,
    }


SITE_NAMES = {"linkedin": "LinkedIn", "indeed": "Indeed", "glassdoor": "Glassdoor",
              "zip_recruiter": "ZipRecruiter", "google": "Google"}  # fmt: skip


def site_args(cfg: Config, site: str, term: str, place: str, results: int) -> dict[str, Any]:
    """One search on one JobSpy site. Indeed and Glassdoor apply age, remote and job type
    together; LinkedIn gets linkedin_args."""
    if site == "linkedin":
        return linkedin_args(cfg, term, place, results)
    return {
        "site_name": [site],
        "search_term": term,
        "location": place,
        "is_remote": cfg.remote_only,
        "job_type": cfg.job_type or None,
        "results_wanted": results,
        "hours_old": cfg.hours_old or None,
        "country_indeed": cfg.country,
        "fetch_description": True,
        "description_format": "markdown",
        "enforce_annual_salary": False,
        "verbose": 0,
    }


def _blocked(messages: list[str]) -> bool:
    return any(re.search(r"\b429\b|too many requests|blocked", m, re.I) for m in messages)


def site_rows(
    cfg: Config,
    site: str,
    scrape: Scraper | None,
    errors: list[str],
    *,
    results: int,
    terms: list[str] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[tuple[Mapping[str, Any], str]]:
    """One JobSpy site's results, (row, label), one search per search term and location.
    LinkedIn: at most LINKEDIN_SEARCHES searches, a pause of a few seconds between them.
    When the site says too many requests (HTTP 429) it stops for this run and says so; it
    never tries again in a loop."""
    if scrape is None:
        from jobspy import scrape_jobs as scrape

    name = SITE_NAMES.get(site, site)
    linked = site == "linkedin"
    pairs = [(t, p) for t in (terms or cfg.search_terms) for p in (cfg.locations or [""])]
    if linked and len(pairs) > LINKEDIN_SEARCHES:
        errors.append(
            f"LinkedIn: only the first {LINKEDIN_SEARCHES} of {len(pairs)} searches "
            "(search term x location) are run, to stay under its limits"
        )
        pairs = pairs[:LINKEDIN_SEARCHES]
    for n, (term, place) in enumerate(pairs):
        if n and linked:
            sleep(random.uniform(*LINKEDIN_PAUSE))
        label = f"{term} / {place}" if place else term
        said: list[str] = []
        try:
            with _jobspy_messages(said, f"{label} ({name})"):
                frame = scrape(**site_args(cfg, site, term, place, results))
        except Exception as exc:
            said.append(f"{label} ({name}): {exc}")
            frame = None
        yield from ((row, label) for row in _rows(frame))
        if _blocked(said):
            errors.append(
                LINKEDIN_BLOCKED if linked else f"{name} says too many requests, try again later"
            )
            return
        errors += said


def linkedin_rows(
    cfg: Config,
    scrape: Scraper | None,
    errors: list[str],
    *,
    results: int = LINKEDIN_RESULTS,
    terms: list[str] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[tuple[Mapping[str, Any], str]]:
    return site_rows(cfg, "linkedin", scrape, errors, results=results, terms=terms, sleep=sleep)


def too_old(posted: str | None, hours: int, today: date | None = None) -> bool:
    """Posted before the last `hours` (by day: job boards give the date only)."""
    if not posted or not hours:
        return False
    try:
        day = date.fromisoformat(str(posted)[:10])
    except ValueError:
        return False
    return day < (today or date.today()) - timedelta(days=math.ceil(hours / 24))


def linkedin_reason(job: Job, cfg: Config, today: date | None = None) -> str | None:
    """Our own checks for a LinkedIn result, which may ignore its filters: age and US (remote
    and contract are checked for every site by drop_reason)."""
    from jobhunt.explore import open_to_us

    if too_old(job.date_posted, cfg.hours_old, today):
        return f"older than {cfg.hours_old} hours"
    if cfg.country.lower() in ("usa", "us") and not open_to_us(job.location or ""):
        return "not in the US"
    return None
