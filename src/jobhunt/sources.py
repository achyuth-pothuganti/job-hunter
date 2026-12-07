"""Job sources besides JobSpy: Dice, and company career portals (Greenhouse, Lever, Ashby,
Workable, SmartRecruiters).

Dice: its search page lists job links (filtered to remote + contract by Dice itself), and
each job page carries a schema.org JobPosting record, read by posting.from_jsonld.

Career portals: these hiring systems publish every company's open jobs as public
JSON, meant for exactly this. You list the companies in config.yaml under `companies`,
e.g. "greenhouse:gitlab" (the name is the one in the company's job-board link).
"""

from __future__ import annotations

import html
import json
import re
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

from jobhunt.config import Config
from jobhunt.db import Job, normalize_url
from jobhunt.posting import PostingError, fetch_html, from_jsonld, html_to_text

Fetch = Callable[[str], str]  # url -> body text
Known = Callable[[str], bool]  # is this link already in your list?

# --- Dice ------------------------------------------------------------------------------

DICE_TYPES = {"contract": "CONTRACTS", "fulltime": "FULLTIME", "parttime": "PARTTIME"}
DICE_LINK = re.compile(r"https://www\.dice\.com/job-detail/[0-9a-f-]{36}")


def dice_search_url(term: str, cfg: Config) -> str:
    params: dict[str, Any] = {"q": term, "countryCode": "US", "pageSize": cfg.results_per_search}
    if cfg.remote_only:
        params["filters.workplaceTypes"] = "Remote"
    if cfg.job_type in DICE_TYPES:
        params["filters.employmentType"] = DICE_TYPES[cfg.job_type]
    for hours, label in ((24, "ONE"), (72, "THREE"), (168, "SEVEN")):
        if cfg.hours_old and cfg.hours_old <= hours:
            params["filters.postedDate"] = label
            break
    return "https://www.dice.com/jobs?" + urlencode(params)


def dice_jobs(
    cfg: Config,
    errors: list[str],
    *,
    fetch: Fetch = fetch_html,
    known: Known = lambda _u: False,
    pause: float = 0.5,
) -> Iterator[tuple[Job, str]]:
    """(job, search label) for every Dice posting not already in your list."""
    seen: set[str] = set()
    for term in cfg.search_terms:
        label = f"{term} / Dice"
        try:
            page = fetch(dice_search_url(term, cfg))
        except PostingError as exc:
            errors.append(f"{label}: {exc}")
            continue
        links = list(dict.fromkeys(DICE_LINK.findall(page)))[: cfg.results_per_search]
        for link in links:
            if link in seen or known(link):
                seen.add(link)
                continue
            seen.add(link)
            time.sleep(pause)  # be polite: one page at a time
            try:
                job = from_jsonld(fetch(link), link)
            except PostingError as exc:
                errors.append(f"{label}: {link}: {exc}")
                continue
            if job is not None:
                job.site = "dice.com"
                yield job, label


# --- career portals --------------------------------------------------------------------

STRONG_CONTRACT = re.compile(
    r"\b(contract (role|position|opportunity|assignment|engagement|basis|term)|"
    r"contract[\s-]to[\s-]hire|independent contractor|c2c|corp[\s-]to[\s-]corp|1099|"
    r"w-?2 contract|contractor role|fixed[\s-]term contract)\b",
    re.IGNORECASE,
)
GENERIC_WORDS = {
    "developer", "engineer", "senior", "sr", "junior", "lead", "full", "stack", "fullstack",
    "software", "backend", "frontend", "front", "end", "back", "web", "remote", "contract",
    "programmer", "architect", "and", "with", "the", "of", "in", "for",
}  # fmt: skip


def topic_words(cfg: Config) -> list[str]:
    """What a portal job must mention to be worth scoring: the company_keywords you set,
    or else the specific words in your search terms (python, django, aws...)."""
    if cfg.company_keywords:
        return [k.lower() for k in cfg.company_keywords]
    words = re.findall(r"[a-z0-9+#.]+", " ".join(cfg.search_terms).lower())
    return list(dict.fromkeys(w for w in words if w not in GENERIC_WORDS))


def _mentions(text: str, words: list[str]) -> bool:
    low = f" {text.lower()} "
    return any(re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", low) for w in words)


def _contract_label(title: str, labels: str, text: str) -> str:
    """Portals rarely label contracts; say 'contract' only when the posting does."""
    if re.search(r"contract", f"{title} {labels}", re.IGNORECASE) or STRONG_CONTRACT.search(text):
        return "contract"
    return labels.strip() or "not stated"


def _iso_date(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):  # Lever: milliseconds since 1970
        return datetime.fromtimestamp(value / 1000, UTC).date().isoformat()
    return str(value)[:10]


def greenhouse(slug: str, fetch: Fetch) -> list[Job]:
    base = f"https://boards-api.greenhouse.io/v1/boards/{slug}"
    name = json.loads(fetch(base)).get("name") or slug
    out = []
    for j in json.loads(fetch(f"{base}/jobs?content=true")).get("jobs", []):
        description = html_to_text(html.unescape(j.get("content") or ""))
        meta = " ".join(
            str(m.get("value")) for m in j.get("metadata") or [] if m.get("value") is not None
        )
        title = str(j.get("title") or "").strip()
        location = (j.get("location") or {}).get("name")
        out.append(
            Job(
                url=j["absolute_url"],
                title=title,
                company=j.get("company_name") or name,
                location=location,
                remote=True if location and "remote" in location.lower() else None,
                job_type=_contract_label(
                    title, meta if "contract" in meta.lower() else "", description
                ),
                date_posted=_iso_date(j.get("first_published") or j.get("updated_at")),
                description=description,
                site="greenhouse",
            )
        )
    return out


def lever(slug: str, fetch: Fetch) -> list[Job]:
    out = []
    for j in json.loads(fetch(f"https://api.lever.co/v0/postings/{slug}?mode=json")):
        cats = j.get("categories") or {}
        parts = [j.get("descriptionPlain") or ""]
        for block in j.get("lists") or []:
            parts.append(f"{block.get('text', '')}\n{html_to_text(block.get('content') or '')}")
        parts.append(j.get("additionalPlain") or "")
        description = "\n\n".join(p for p in parts if p.strip())
        title = str(j.get("text") or "").strip()
        workplace = str(j.get("workplaceType") or "").lower()
        location = cats.get("location")
        out.append(
            Job(
                url=j["hostedUrl"],
                title=title,
                company=slug.replace("-", " ").title(),
                location=f"{location} ({workplace})" if workplace and location else location,
                remote={"remote": True, "hybrid": False, "onsite": False}.get(workplace),
                job_type=_contract_label(title, str(cats.get("commitment") or ""), description),
                date_posted=_iso_date(j.get("createdAt")),
                description=description,
                site="lever",
            )
        )
    return out


def ashby(slug: str, fetch: Fetch) -> list[Job]:
    url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"
    out = []
    for j in json.loads(fetch(url)).get("jobs", []):
        if j.get("isListed") is False:
            continue
        workplace = str(j.get("workplaceType") or "").lower()
        remote = {"remote": True, "hybrid": False, "onsite": False}.get(workplace)
        if remote is None and j.get("isRemote"):
            remote = True
        title = str(j.get("title") or "").strip()
        kind = str(j.get("employmentType") or "")
        kind = {"FullTime": "fulltime", "PartTime": "parttime", "Contract": "contract",
                "Temporary": "temporary", "Intern": "internship"}.get(kind, kind)  # fmt: skip
        description = j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml") or "")
        pay = (j.get("compensation") or {}).get("compensationTierSummary")
        out.append(
            Job(
                url=j["jobUrl"],
                title=title,
                company=slug.replace("-", " ").title(),
                location=j.get("location"),
                remote=remote,
                job_type=_contract_label(title, kind, description),
                salary=pay or None,
                date_posted=_iso_date(j.get("publishedAt")),
                description=description,
                site="ashby",
            )
        )
    return out


def workable(slug: str, fetch: Fetch) -> list[Job]:
    data = json.loads(
        fetch(f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true")
    )
    name = data.get("name") or slug
    out = []
    for j in data.get("jobs") or []:
        title = str(j.get("title") or "").strip()
        description = html_to_text(j.get("description") or "")
        where = ", ".join(str(x) for x in (j.get("city"), j.get("state"), j.get("country")) if x)
        remote = True if j.get("telecommuting") else None
        out.append(
            Job(
                url=j.get("url") or j.get("shortlink"),
                title=title,
                company=name,
                location=f"Remote ({where})" if remote and where else where or None,
                remote=remote,
                job_type=_contract_label(title, str(j.get("employment_type") or ""), description),
                date_posted=_iso_date(j.get("published_on") or j.get("created_at")),
                description=description,
                site="workable",
            )
        )
    return out


def smartrecruiters(slug: str, fetch: Fetch) -> list[Job]:
    """US postings, newest 100 (big companies list thousands). No descriptions here: the
    full posting is read when you add the job."""
    url = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?country=us&limit=100"
    out = []
    for j in json.loads(fetch(url)).get("content") or []:
        company = j.get("company") or {}
        loc = j.get("location") or {}
        title = str(j.get("name") or "").strip()
        kind = str((j.get("typeOfEmployment") or {}).get("label") or "")
        who = company.get("identifier") or slug
        out.append(
            Job(
                url=f"https://jobs.smartrecruiters.com/{who}/{j['id']}",
                title=title,
                company=company.get("name") or slug,
                location=loc.get("fullLocation"),
                remote=True if loc.get("remote") else (False if loc.get("hybrid") else None),
                job_type=_contract_label(title, kind, ""),
                date_posted=_iso_date(j.get("releasedDate")),
                description="",
                site="smartrecruiters",
            )
        )
    return out


READERS: dict[str, Callable[[str, Fetch], list[Job]]] = {
    "greenhouse": greenhouse,
    "lever": lever,
    "ashby": ashby,
    "workable": workable,
    "smartrecruiters": smartrecruiters,
}


def _fetch_big(url: str) -> str:
    return fetch_html(url, limit=30_000_000)  # big companies list hundreds of jobs


def portal_jobs(
    cfg: Config,
    errors: list[str],
    *,
    fetch: Fetch = _fetch_big,
    known: Known = lambda _u: False,
) -> Iterator[tuple[Job, str]]:
    """(job, search label) for portal jobs that mention your topics and are recent enough.
    Remote/contract/title rules are applied afterwards, like every other source."""
    words = topic_words(cfg)
    oldest = (
        (datetime.now(UTC) - timedelta(hours=cfg.hours_old)).date().isoformat()
        if cfg.hours_old
        else None
    )
    for entry in cfg.companies:
        portal, slug = entry.split(":", 1)
        label = f"{slug} careers ({portal})"
        try:
            jobs = READERS[portal](slug, fetch)
        except (PostingError, ValueError, KeyError) as exc:
            errors.append(f"{label}: couldn't read the job board ({exc})")
            continue
        for job in jobs:
            if known(job.url):
                continue
            if oldest and job.date_posted and job.date_posted < oldest:
                continue
            if words and not _mentions(f"{job.title}\n{job.description or ''}", words):
                continue
            yield job, label


def known_in(urls: set[str]) -> Known:
    normalized = {normalize_url(u) for u in urls}
    return lambda url: normalize_url(url) in normalized
