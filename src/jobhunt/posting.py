"""Read one job posting from a link you give it, or from text you copied.

Most job pages (Dice, company career sites, Greenhouse, Lever, Workday...) embed a
structured JobPosting record (schema.org JSON-LD) for search engines: that's read first.
LinkedIn job links are read from LinkedIn's public job page. If a page can't be read
(blocked, needs sign-in), copy the job description and add it as text instead.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlsplit

from jobhunt.db import Job
from jobhunt.llm import Ask

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)
MAX_BYTES = 3_000_000

JOB_TYPES = {
    "CONTRACTOR": "contract",
    "CONTRACT": "contract",
    "FULL_TIME": "fulltime",
    "PART_TIME": "parttime",
    "TEMPORARY": "temporary",
    "INTERN": "internship",
}


class PostingError(Exception):
    pass


Fetch = Callable[[str], str]  # url -> html


def fetch_html(url: str, limit: int = MAX_BYTES) -> str:
    import requests

    try:
        resp = requests.get(
            url,
            headers={"user-agent": USER_AGENT, "accept-language": "en-US,en;q=0.9"},
            timeout=20,
            stream=True,
        )
    except requests.RequestException as exc:
        raise PostingError(f"couldn't reach the page ({exc.__class__.__name__})") from exc
    if resp.status_code in (401, 403, 429, 999):
        raise PostingError(f"the site blocked the request (HTTP {resp.status_code})")
    if resp.status_code != 200:
        raise PostingError(f"the page answered HTTP {resp.status_code}")
    body = resp.raw.read(limit, decode_content=True)
    return body.decode(resp.encoding or "utf-8", errors="replace")


API_AGENT = "JobHunter/1.0 (personal job search)"


def fetch_api(
    url: str, data: dict[str, Any] | None = None, limit: int = 30_000_000, timeout: float = 20
) -> str:
    """A public job list (company career pages, Common Crawl): says who is asking, sends
    JSON when data is given (Workday), and gives up after `timeout` seconds."""
    import requests

    headers = {"user-agent": API_AGENT, "accept": "application/json, text/html;q=0.9"}
    try:
        if data is None:
            resp = requests.get(url, headers=headers, timeout=timeout, stream=True)
        else:
            resp = requests.post(url, headers=headers, json=data, timeout=timeout, stream=True)
    except requests.RequestException as exc:
        raise PostingError(f"couldn't reach the page ({exc.__class__.__name__})") from exc
    if resp.status_code in (401, 403, 429, 999):
        raise PostingError(f"the site blocked the request (HTTP {resp.status_code})")
    if resp.status_code != 200:
        raise PostingError(f"the page answered HTTP {resp.status_code}")
    body = resp.raw.read(limit, decode_content=True)
    return body.decode(resp.encoding or "utf-8", errors="replace")


def fetch_range(url: str, *, start: int, end: int, timeout: float = 60) -> tuple[bytes, int]:
    """Bytes start..end (inclusive) of a big public file, and the file's whole size."""
    import requests

    headers = {"user-agent": API_AGENT, "range": f"bytes={start}-{end}"}
    try:
        resp = requests.get(url, headers=headers, timeout=timeout)
    except requests.RequestException as exc:
        raise PostingError(f"couldn't reach the page ({exc.__class__.__name__})") from exc
    if resp.status_code in (401, 403, 429, 999):
        raise PostingError(f"the site blocked the request (HTTP {resp.status_code})")
    if resp.status_code == 416:  # asked past the end of the file
        size = re.search(r"/(\d+)", resp.headers.get("content-range", ""))
        return b"", int(size.group(1)) if size else start
    if resp.status_code != 206:
        raise PostingError(f"the page answered HTTP {resp.status_code}")
    size = re.search(r"/(\d+)", resp.headers.get("content-range", ""))
    return resp.content, int(size.group(1)) if size else start + len(resp.content)


def html_to_text(html: str) -> str:
    from markdownify import markdownify

    text = markdownify(html, strip=["img", "script", "style"], heading_style="ATX")
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# --- JSON-LD (schema.org JobPosting) --------------------------------------------------


def _ld_objects(html: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw in re.findall(
        r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", html, re.S | re.I
    ):
        try:
            data = json.loads(raw.strip())
        except ValueError:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                out.append(item)
                stack.extend(v for k, v in item.items() if k == "@graph" and isinstance(v, list))
            elif isinstance(item, list):
                stack.extend(item)
    return out


def _salary(base: Any) -> str | None:
    if not isinstance(base, dict):
        return None
    value = base.get("value") if isinstance(base.get("value"), dict) else base
    lo, hi = value.get("minValue"), value.get("maxValue")
    if lo is None and hi is None:
        lo = value.get("value")
    if lo is None and hi is None:
        return None
    unit = str(value.get("unitText") or base.get("unitText") or "").lower()
    unit = {
        "hour": "hourly",
        "year": "yearly",
        "month": "monthly",
        "week": "weekly",
        "day": "daily",
    }.get(unit, unit)
    sign = "$" if (base.get("currency") or "USD") == "USD" else f"{base.get('currency')} "

    def money(v: Any) -> str:
        try:
            return f"{sign}{float(v):,.0f}"
        except (TypeError, ValueError):
            return str(v)

    amounts = "-".join(dict.fromkeys(money(v) for v in (lo, hi) if v is not None))
    if not re.search(r"[1-9]", amounts):  # Dice writes "$00 - $00" when pay isn't listed
        return None
    return f"{amounts} {unit}".strip()


def _place(loc: Any) -> str | None:
    locs = loc if isinstance(loc, list) else [loc]
    for item in locs:
        if not isinstance(item, dict):
            continue
        addr = item.get("address", item)
        if isinstance(addr, dict):
            parts = [addr.get("addressLocality"), addr.get("addressRegion")]
            text = ", ".join(str(p) for p in parts if p)
            if text:
                return text
    return None


def from_jsonld(html: str, url: str) -> Job | None:
    for obj in _ld_objects(html):
        kind = obj.get("@type")
        kinds = kind if isinstance(kind, list) else [kind]
        if "JobPosting" not in kinds:
            continue
        description = html_to_text(str(obj.get("description") or ""))
        if not obj.get("title") or len(description) < 100:
            continue
        org = obj.get("hiringOrganization")
        types = obj.get("employmentType") or []
        types = types if isinstance(types, list) else [types]
        mapped = [JOB_TYPES.get(str(t).upper().replace("-", "_"), str(t).lower()) for t in types]
        location_type = str(obj.get("jobLocationType") or "").upper()
        return Job(
            url=url,
            title=re.sub(r"\s+", " ", str(obj["title"])).strip(),
            company=org.get("name") if isinstance(org, dict) else (org or None),
            location=_place(obj.get("jobLocation")) or ("Remote" if location_type else None),
            remote=True if location_type == "TELECOMMUTE" else None,
            job_type=", ".join(dict.fromkeys(mapped)) or None,
            salary=_salary(obj.get("baseSalary")),
            date_posted=str(obj.get("datePosted") or "")[:10] or None,
            description=description,
            site=urlsplit(url).netloc.removeprefix("www."),
        )
    return None


# --- LinkedIn --------------------------------------------------------------------------


def linkedin_id(url: str) -> str | None:
    parts = urlsplit(url)
    if "linkedin.com" not in parts.netloc:
        return None
    query = parse_qs(parts.query)
    if query.get("currentJobId"):
        return query["currentJobId"][0]
    m = re.search(r"/jobs/view/(?:[^/]*?-)?(\d{6,})", parts.path)
    return m.group(1) if m else None


def from_linkedin(html: str, url: str) -> Job | None:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")

    def text(selector: str) -> str | None:
        tag = soup.select_one(selector)
        return re.sub(r"\s+", " ", tag.get_text(" ", strip=True)) if tag else None

    body = soup.select_one("div.show-more-less-html__markup, div.description__text")
    title = text("h1.top-card-layout__title, h2.top-card-layout__title, h1, h2")
    if body is None or not title:
        return None
    criteria = {}
    for item in soup.select("li.description__job-criteria-item"):
        key, value = item.select_one("h3"), item.select_one("span")
        if key and value:
            criteria[key.get_text(strip=True).lower()] = value.get_text(strip=True)
    kind = criteria.get("employment type", "").lower().replace("-", "").replace(" ", "")
    location = text("span.topcard__flavor--bullet")
    head = f"{title} {location or ''}".lower()
    return Job(
        url=url,
        title=title,
        company=text("a.topcard__org-name-link, span.topcard__flavor"),
        location=location,
        remote=True if "remote" in head else None,
        job_type=kind or None,
        description=html_to_text(str(body)),
        site="linkedin.com",
    )


def canonical_url(url: str) -> str:
    """The link a job is stored under (LinkedIn has many links for one job)."""
    job_id = linkedin_id(url)
    return f"https://www.linkedin.com/jobs/view/{job_id}" if job_id else url.strip()


JOB_LINK = re.compile(
    r"https?://(?:[a-z]+\.)?linkedin\.com/(?:comm/)?jobs/view/[^\s\"'<>]*?\d{6,}"
    r"|https?://www\.dice\.com/job-detail/[0-9a-f-]{36}",
    re.IGNORECASE,
)


def board_job_link(url: str) -> str | None:
    """The plain link of a LinkedIn, Dice or Indeed job, or None if it isn't one."""
    parts = urlsplit(url.strip())
    host = parts.netloc.lower()
    if "linkedin.com" in host and "/jobs/view/" in parts.path:
        job = linkedin_id(url)
        return f"https://www.linkedin.com/jobs/view/{job}" if job else None
    if host.endswith("dice.com"):
        m = re.search(r"/job-detail/([0-9a-f-]{36})", parts.path, re.I)
        return f"https://www.dice.com/job-detail/{m.group(1).lower()}" if m else None
    if host.endswith("indeed.com"):
        jk = parse_qs(parts.query).get("jk") or parse_qs(parts.query).get("vjk")
        if jk and re.fullmatch(r"[0-9a-f]{16}", jk[0]):
            return f"https://www.indeed.com/viewjob?jk={jk[0]}"
    return None


def job_links(text: str) -> list[str]:
    """Every LinkedIn or Dice job link in some text (an alert email, a list), deduplicated."""
    return list(dict.fromkeys(canonical_url(m) for m in JOB_LINK.findall(text)))


# --- pasted text -----------------------------------------------------------------------

EXTRACT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "company": {"type": "string", "description": "'' if not stated"},
        "location": {"type": "string", "description": "'' if not stated"},
        "remote": {"type": "string", "enum": ["yes", "no", "unknown"]},
        "job_type": {
            "type": "string",
            "enum": ["contract", "fulltime", "parttime", "temporary", "internship", "unknown"],
        },
        "salary": {"type": "string", "description": "As written, e.g. '$70-80/hr'; '' if none"},
    },
    "required": ["title", "company", "location", "remote", "job_type", "salary"],
    "additionalProperties": False,
}

EXTRACT_PROMPT = """Read this job posting and fill in the fields exactly as the posting states them.
Use '' or 'unknown' when the posting doesn't say. C2C, 1099 and W2 contract are 'contract'.

POSTING:
{text}
"""


def from_text(ask: Ask, text: str, url: str | None = None, *, shortest: int = 200) -> Job:
    """A job from text you pasted. `shortest`: hiring posts are often a few lines."""
    text = text.strip()
    if len(text) < shortest:
        raise PostingError("that's too short to be a job description; copy the whole posting")
    info = ask(EXTRACT_PROMPT.format(text=text[:20000]), EXTRACT_SCHEMA)
    if not info.get("title"):
        raise PostingError("couldn't find a job title in that text")
    digest = hashlib.sha256(" ".join(text.split()).encode()).hexdigest()[:16]
    return Job(
        url=url or f"pasted:{digest}",
        title=info["title"].strip(),
        company=info.get("company") or None,
        location=info.get("location") or None,
        remote={"yes": True, "no": False}.get(info.get("remote", "unknown")),
        job_type=None if info.get("job_type") in (None, "unknown") else info["job_type"],
        salary=info.get("salary") or None,
        description=text,
        site=urlsplit(url).netloc.removeprefix("www.") if url else "pasted",
    )


# --- entry point -----------------------------------------------------------------------


@dataclass(slots=True)
class Reader:
    ask: Ask
    fetch: Fetch = fetch_html

    def from_url(self, url: str) -> Job:
        url = url.strip()
        if not re.match(r"^https?://", url):
            raise PostingError("that isn't a web link (it should start with https://)")
        job_id = linkedin_id(url)
        if job_id:
            canonical = f"https://www.linkedin.com/jobs/view/{job_id}"
            html = self.fetch(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}")
            job = from_linkedin(html, canonical)
            if job is None:
                raise PostingError("LinkedIn didn't show the job (it may need sign-in)")
            return job
        html = self.fetch(url)
        job = from_jsonld(html, url)
        if job is not None:
            return job
        # No structured data: fall back to the page's text, if there's enough of it.
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "nav", "header", "footer", "noscript"]):
            tag.decompose()
        text = re.sub(r"\n\s*\n+", "\n\n", soup.get_text("\n")).strip()
        if len(text) < 500:
            raise PostingError("the page has no readable job description (it may need sign-in)")
        return from_text(self.ask, text, url)
