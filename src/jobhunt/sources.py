"""Job sources besides JobSpy: Dice, and company career portals (Greenhouse, Lever, Ashby,
Workable, SmartRecruiters, Paylocity, CATS and Workday).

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
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

from jobhunt import sitemaps
from jobhunt.config import Config
from jobhunt.db import Job, normalize_url
from jobhunt.posting import PostingError, fetch_html, from_jsonld, html_to_text

Fetch = Callable[..., str]  # url (and JSON data to POST, for Workday) -> body text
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


@dataclass(frozen=True, slots=True)
class Wanted:
    """What you look for, for hiring systems that can search on their side (Workday): your
    topic words, remote only / contract only, and your title rules (who gets a detail page)."""

    words: tuple[str, ...] = ()
    remote: bool = False
    contract: bool = False
    skip_titles: tuple[str, ...] = field(default=())

    def title_ok(self, title: str) -> bool:
        have = set(re.findall(r"[a-z0-9+#]+", title.lower()))
        for word in self.skip_titles:
            need = set(re.findall(r"[a-z0-9+#]+", word.lower()))
            if need and need <= have:
                return False
        return True


def wanted_from(cfg: Config) -> Wanted:
    return Wanted(
        words=tuple(topic_words(cfg)[:WORKDAY_SEARCHES]),
        remote=cfg.remote_only,
        contract=cfg.job_type == "contract",
        skip_titles=tuple(cfg.exclude_title_words),
    )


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


# --- Paylocity, CATS (staffing agencies) and Workday ----------------------------------


def _page_data(html_text: str) -> dict[str, Any]:
    """The `window.pageData = {...};` object a Paylocity jobs page carries."""
    at = html_text.find("window.pageData")
    start = html_text.find("{", at) if at >= 0 else -1
    if start < 0:
        raise PostingError("Paylocity page not readable (no job data on it)")
    try:
        data, _ = json.JSONDecoder().raw_decode(html_text[start:])
    except ValueError as exc:
        raise PostingError("Paylocity page not readable") from exc
    return data if isinstance(data, dict) else {}


def paylocity(guid: str, fetch: Fetch) -> list[Job]:
    """recruiting.paylocity.com/recruiting/jobs/All/{guid}: the list has no descriptions;
    the full posting is read when you add the job."""
    data = _page_data(fetch(f"https://recruiting.paylocity.com/recruiting/jobs/All/{guid}"))
    name = str(data.get("ModuleTitle") or "").strip() or "Paylocity company"
    out = []
    for j in data.get("Jobs") or []:
        if j.get("IsInternal"):
            continue
        title = str(j.get("JobTitle") or "").strip()
        place = j.get("JobLocation") or {}
        where = str(j.get("LocationName") or "").strip()
        city = ", ".join(str(place[k]).title() if k == "City" else str(place[k])
                         for k in ("City", "State") if place.get(k))  # fmt: skip
        location = f"{where} ({city})" if city and city.lower() not in where.lower() else where
        remote = True if j.get("IsRemote") else (False if "hybrid" in where.lower() else None)
        out.append(
            Job(
                url=f"https://recruiting.paylocity.com/recruiting/jobs/Details/{j['JobId']}/{guid}",
                title=title,
                company=name,
                location=location or None,
                remote=remote,
                job_type=_contract_label(title, "", ""),
                date_posted=_iso_date(j.get("PublishedDate")),
                description=html_to_text(str(j.get("Description") or "")),
                site="paylocity",
            )
        )
    return out


CATS_ROW = re.compile(r'<a[^>]+class="table-row"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.S)
CATS_MAX_PAGES = 100  # job pages read per company per run (only ones not seen before)


def _cell(row: str, label: str) -> str:
    m = re.search(rf'data-label="{label}"[^>]*>(.*?)</div>', row, re.S)
    return html.unescape(re.sub(r"<[^>]+>", " ", m.group(1))).strip() if m else ""


def _cats_field(text: str, name: str) -> str:
    m = re.search(rf"^\s*{name}:\s*(.+?)\s*$", text, re.M | re.I)
    return m.group(1).strip() if m else ""


def cats(slug: str, fetch: Fetch, seen: Known | None = None) -> list[Job]:
    """{sub}.catsone.com/careers/{portalId}/jobs: the list gives title and place; each new
    job page gives the type (og:description "Type: Contract") and the description."""
    from bs4 import BeautifulSoup

    sub, portal_id = slug.split("/", 1)
    base = f"https://{sub}.catsone.com"
    page = fetch(f"{base}/careers/{portal_id}/jobs")
    m = re.search(r"<title>[^<|]*\|\s*([^<]+)</title>", page)
    name = html.unescape(m.group(1)).strip() if m else sub.replace("-", " ").title()
    out = []
    read = 0
    for href, row in CATS_ROW.findall(page):
        if f"/careers/{portal_id}/jobs/" not in href:
            continue
        url = href if href.startswith("http") else f"{base}{href}"
        title_m = re.search(r'class="[^"]*title-cell[^"]*"[^>]*>(.*?)</div>', row, re.S)
        title = html.unescape(re.sub(r"<[^>]+>", " ", title_m.group(1) if title_m else "")).strip()
        location = _cell(row, "Location")
        kind, description, posted = "", "", None
        if (seen is None or not seen(url)) and read < CATS_MAX_PAGES:
            read += 1
            try:
                job_page = fetch(url)
            except PostingError:
                job_page = ""
            soup = BeautifulSoup(job_page, "html.parser")
            meta = soup.find("meta", attrs={"property": "og:description"})
            summary = str(meta.get("content") or "") if meta else ""
            kind = _cats_field(summary, "Type")
            location = _cats_field(summary, "Location") or location
            body = soup.select_one(".job-description")
            description = html_to_text(str(body)) if body else summary
            when = re.search(r'datePosted\\?",\s*\[\\?"D\\?",\s*(\d{10,13})\]', job_page)
            posted = _iso_date(int(when.group(1))) if when else None
        out.append(
            Job(
                url=url,
                title=title,
                company=name,
                location=location or None,
                remote=True if "remote" in f"{location} {kind}".lower() else None,
                job_type=_contract_label(title, kind, description),
                date_posted=posted,
                description=description,
                site="cats",
            )
        )
    return out


WORKDAY_MAX = 200  # matching jobs listed per company
WORKDAY_DETAILS = 40  # detail pages read per company per run (new jobs, titles you'd keep)
WORKDAY_SEARCHES = 3  # topic words searched one at a time (Workday takes one search text)
WORKDAY_PAUSE = 0.5  # seconds between requests to one company's Workday site
_WORKDAY_REMOTE = re.compile(r"\bremote\b", re.I)
_WORKDAY_CONTRACT = re.compile(r"\b(contract\w*|contingent|temporary|temp|fixed[\s-]term)\b", re.I)
_WORKDAY_ID = re.compile(r"_([A-Za-z0-9][A-Za-z0-9.-]*)$")


def _workday_posted(text: str, today: datetime | None = None) -> str | None:
    """'Posted Today', 'Posted Yesterday', 'Posted 3 Days Ago', 'Posted 30+ Days Ago'."""
    day = (today or datetime.now(UTC)).date()
    t = (text or "").lower()
    if "today" in t:
        return day.isoformat()
    if "yesterday" in t:
        return (day - timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\+?\s*days?", t)
    return (day - timedelta(days=int(m.group(1)))).isoformat() if m else None


def workday_id(path: str) -> str:
    """The job id at the end of a Workday job path ('/job/Santa-Clara/Engineer_JR2031271'),
    the same in every location it is posted in; "" if there is none."""
    m = _WORKDAY_ID.search(path.rstrip("/"))
    return m.group(1) if m else ""


def _workday_facets(facets: Any, wanted: Wanted) -> dict[str, list[str]]:
    """The site's own filters for remote and contract jobs, when you want those and the
    site offers them: {facetParameter: [value ids]}. The first facet that fits each wins
    (two facets are ANDed, which could hide everything)."""
    out: dict[str, list[str]] = {}
    todo = [(wanted.remote, _WORKDAY_REMOTE), (wanted.contract, _WORKDAY_CONTRACT)]
    flat: list[dict[str, Any]] = []
    stack = list(facets) if isinstance(facets, list) else []
    while stack:  # some sites group facets (locationMainGroup holds the locations)
        f = stack.pop(0)
        if not isinstance(f, dict):
            continue
        values = [v for v in f.get("values") or [] if isinstance(v, dict)]
        stack += [v for v in values if v.get("facetParameter")]
        flat.append(f)
    for on, rule in todo:
        if not on:
            continue
        for f in flat:
            param = str(f.get("facetParameter") or "")
            ids = [
                str(v["id"])
                for v in f.get("values") or []
                if isinstance(v, dict) and v.get("id") and not v.get("facetParameter")
                and rule.search(str(v.get("descriptor") or ""))
                and not re.search(r"\b(non|not|no)[\s-]", str(v.get("descriptor") or ""), re.I)
            ]  # fmt: skip
            if param and ids and param not in out:
                out[param] = ids
                break
    return out


def _workday_json(body: str) -> dict[str, Any]:
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise PostingError("Workday site not readable (check the career link)") from exc
    if not isinstance(data, dict):
        raise PostingError("Workday site not readable (check the career link)")
    return data


def _workday_list(
    api: str, fetch: Fetch, text: str, wanted: Wanted, room: int, wait: Callable[[], None]
) -> list[dict[str, Any]]:
    """Up to `room` postings for one search text, Workday filtering on its side."""
    applied: dict[str, list[str]] = {}
    out: list[dict[str, Any]] = []
    offset = total = 0
    first = True
    while len(out) < room:
        wait()
        body = {"limit": 20, "offset": offset, "searchText": text, "appliedFacets": applied}
        data = _workday_json(fetch(f"{api}/jobs", data=body))
        if first:
            first = False
            applied = _workday_facets(data.get("facets"), wanted)
            if applied:  # ask for the first page again, with the site's own filters
                continue
        batch = data.get("jobPostings") or []
        if offset == 0:  # only the first page says how many there are
            total = int(data.get("total") or 0)
        out += batch
        offset += 20
        if len(batch) < 20 or offset >= total:
            break
    return out[:room]


def workday(
    slug: str,
    fetch: Fetch,
    seen: Known | None = None,
    wanted: Wanted | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> list[Job]:
    """{tenant}.{wdN}.myworkdayjobs.com/{site}. The list is searched on Workday's side for
    your topic words (one search each) and narrowed with the site's remote/contract filters
    when you want those, up to WORKDAY_MAX jobs, a short pause between requests. It gives
    only title, "N Locations" and "Posted 3 Days Ago", so new jobs whose title your rules
    keep get their detail page (text, time type, location, posted date)."""
    wanted = wanted or Wanted()
    tenant, wd, site = slug.split("/", 2)
    base = f"https://{tenant}.{wd}.myworkdayjobs.com"
    api = f"{base}/wday/cxs/{tenant}/{site}"
    asked = [0]

    def wait() -> None:
        if asked[0]:
            sleep(WORKDAY_PAUSE)
        asked[0] += 1

    postings: dict[str, dict[str, Any]] = {}  # by job id: one job posted in many places
    for text in wanted.words or ("",):
        room = WORKDAY_MAX - len(postings)
        if room <= 0:
            break
        for p in _workday_list(api, fetch, text, wanted, room, wait):
            path = str(p.get("externalPath") or "")
            if path:  # the same id and title in another place is the same job
                key = f"{workday_id(path)}|{str(p.get('title') or '').lower()}"
                postings.setdefault(key if workday_id(path) else path, p)
    rows = list(postings.items())[:WORKDAY_MAX]

    def likely(p: dict[str, Any]) -> bool:
        where = f"{p.get('locationsText') or ''} {p.get('title') or ''}"
        return bool(_WORKDAY_REMOTE.search(where) or _WORKDAY_CONTRACT.search(where))

    todo = [
        key
        for key, p in sorted(rows, key=lambda kv: not likely(kv[1]))
        if wanted.title_ok(str(p.get("title") or ""))
        and (seen is None or not seen(f"{base}/{site}{p['externalPath']}"))
    ][:WORKDAY_DETAILS]
    info_for: dict[str, dict[str, Any]] = {}
    for key in todo:
        wait()
        try:
            data = json.loads(fetch(f"{api}{postings[key]['externalPath']}"))
            info_for[key] = data.get("jobPostingInfo") or {}
        except PostingError as exc:
            if "429" in str(exc):  # "too many requests": the rest wait for the next run
                break
        except (ValueError, AttributeError):
            continue
    out = []
    for key, p in rows:
        path = str(p["externalPath"])
        title = str(p.get("title") or "").strip()
        location = str(p.get("locationsText") or "")
        posted = _workday_posted(str(p.get("postedOn") or ""))
        info = info_for.get(key, {})
        kind = str(info.get("timeType") or "")
        description = html_to_text(str(info.get("jobDescription") or ""))
        if info:
            location = str(info.get("location") or location)
            extra = [str(x) for x in info.get("additionalLocations") or [] if x]
            if extra:
                location = "; ".join([location, *extra])
            country = str((info.get("country") or {}).get("descriptor") or "")
            if country and country.lower() not in location.lower():
                location = f"{location}, {country}"
            if info.get("remoteType"):
                location = f"{location} ({info['remoteType']})"
            posted = _iso_date(info.get("startDate")) or posted
        out.append(
            Job(
                url=f"{base}/{site}{path}",
                title=title,
                company=tenant.replace("-", " ").title(),
                location=location or None,
                remote=True if _WORKDAY_REMOTE.search(location) else None,
                job_type=_contract_label(title, kind, description),
                date_posted=posted,
                description=description,
                site="workday",
            )
        )
    return out


READERS: dict[str, Callable[..., list[Job]]] = {
    "greenhouse": greenhouse,
    "lever": lever,
    "ashby": ashby,
    "workable": workable,
    "smartrecruiters": smartrecruiters,
    "paylocity": paylocity,
    "cats": cats,
    "workday": workday,
    "sitemap": sitemaps.sitemap,
}
# Readers that skip the pages of jobs already stored with their text.
READS_DETAILS = {"cats", "workday", "sitemap"}


def read_board(
    portal: str,
    slug: str,
    fetch: Fetch,
    seen: Known | None = None,
    wanted: Wanted | None = None,
) -> list[Job]:
    """One company's jobs, from any of the hiring systems. `seen`: jobs whose detail page
    needn't be read again; `wanted`: what to search for where the system can (Workday)."""
    if portal == "workday":
        return workday(slug, fetch, seen, wanted)
    if portal in READS_DETAILS:
        return READERS[portal](slug, fetch, seen)
    return READERS[portal](slug, fetch)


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
    from jobhunt.discover import polite

    gentle = polite(fetch)  # a few at a time; a timeout, 5xx or 429 is asked again
    wanted = wanted_from(cfg)
    for entry in cfg.companies:
        portal, slug = entry.split(":", 1)
        label = f"{slug} careers ({portal})"
        try:
            jobs = read_board(portal, slug, gentle, wanted=wanted)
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
