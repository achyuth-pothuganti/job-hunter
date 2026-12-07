"""Any careers site through robots.txt, its sitemaps and JobPosting records (fakes only)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from jobhunt import config, discover, explore, sitemaps
from jobhunt.posting import PostingError

SITE = "https://careers.acme.com"
ROBOTS = """
User-agent: *
Disallow: /jobs/private/
Allow: /jobs/private/open-
Sitemap: https://careers.acme.com/sitemap_index.xml

User-agent: BadBot
Disallow: /
"""
INDEX = """<?xml version="1.0"?><sitemapindex>
<sitemap><loc>https://careers.acme.com/sitemap-pages.xml</loc></sitemap>
<sitemap><loc>https://careers.acme.com/sitemap-jobs.xml</loc></sitemap>
</sitemapindex>"""
PAGES = (
    f"""<urlset><url><loc>{SITE}/about</loc></url><url><loc>{SITE}/careers/</loc></url></urlset>"""
)
JOBS = f"""<urlset>
<url><loc>{SITE}/jobs/101-python-developer</loc><lastmod>2026-12-05</lastmod></url>
<url><loc>{SITE}/jobs/102-no-record</loc><lastmod>2026-12-04</lastmod></url>
<url><loc>{SITE}/jobs/private/103-secret</loc><lastmod>2026-12-06</lastmod></url>
<url><loc>{SITE}/jobs/private/open-104-go</loc><lastmod>2026-12-03</lastmod></url>
<url><loc>https://other.example.com/jobs/105</loc></url>
<url><loc>{SITE}/jobs?page=2</loc></url>
</urlset>"""


def page(title: str) -> str:
    record = {"@context": "https://schema.org", "@type": "JobPosting", "title": title,
              "description": "<p>" + "Build Python services for our platform. " * 5 + "</p>",
              "hiringOrganization": {"@type": "Organization", "name": "Acme Corp"},
              "datePosted": "2026-12-05", "employmentType": "CONTRACTOR",
              "jobLocationType": "TELECOMMUTE"}  # fmt: skip
    return f'<html><script type="application/ld+json">{json.dumps(record)}</script></html>'


class Site:
    def __init__(self) -> None:
        self.asked: list[str] = []
        self.answers: dict[str, Any] = {
            f"{SITE}/": "<html><h1>Careers at Acme</h1></html>",
            f"{SITE}/robots.txt": ROBOTS,
            f"{SITE}/sitemap_index.xml": INDEX,
            f"{SITE}/sitemap-pages.xml": PAGES,
            f"{SITE}/sitemap-jobs.xml": JOBS,
            f"{SITE}/jobs/101-python-developer": page("Python Developer"),
            f"{SITE}/jobs/102-no-record": "<html><h1>Not a posting</h1></html>",
            f"{SITE}/jobs/private/open-104-go": page("Go Developer"),
        }

    def __call__(self, url: str, data: Any = None) -> str:
        self.asked.append(url)
        got = self.answers.get(url)
        if isinstance(got, Exception):
            raise got
        if got is None:
            raise PostingError("the page answered HTTP 404")
        return got


def test_robots_rules() -> None:
    r = sitemaps.parse_robots(ROBOTS)
    assert r.sitemaps == [f"{SITE}/sitemap_index.xml"]
    assert not r.allowed("/jobs/private/103-secret") and r.allowed("/jobs/private/open-104")
    assert r.allowed("/jobs/101")
    ours = sitemaps.parse_robots("User-agent: *\nDisallow:\n\nUser-agent: JobHunter\nDisallow: /")
    assert not ours.allowed("/jobs/1")  # a group for us wins over *
    assert sitemaps.parse_robots("User-agent: *\nDisallow: /*.pdf$").allowed("/jobs/1")


def test_job_page_paths() -> None:
    yes = ["/jobs/101-python", "/careers/backend-engineer", "/positions/123", "/job/abc"]
    no = ["/careers/", "/jobs", "/about", "/blog/careers-advice", "/jobs/search", "/jobs/page/2"]
    assert all(sitemaps.looks_like_job_page(p) for p in yes)
    assert not any(sitemaps.looks_like_job_page(p) for p in no)
    assert sitemaps.looks_like_job_page("/job-details", "id=5")
    assert not sitemaps.looks_like_job_page("/jobs", "page=2")


def test_read_a_careers_site() -> None:
    site = Site()
    jobs, live = sitemaps.read_site("careers.acme.com", site)
    assert live == [f"{SITE}/jobs/101-python-developer", f"{SITE}/jobs/102-no-record",
                    f"{SITE}/jobs/private/open-104-go"]  # fmt: skip
    assert sorted(j.title for j in jobs) == ["Go Developer", "Python Developer"]
    py = next(j for j in jobs if j.title == "Python Developer")
    assert py.company == "Acme Corp" and py.site == "sitemap" and py.remote
    assert f"{SITE}/jobs/private/103-secret" not in site.asked  # robots.txt says no
    # Known pages (stored with text) aren't read again.
    site.asked.clear()
    jobs, _ = sitemaps.read_site("careers.acme.com", site, seen=lambda u: "101" in u)
    assert [j.title for j in jobs] == ["Go Developer"]
    assert f"{SITE}/jobs/101-python-developer" not in site.asked


def test_page_cap_and_stopping(monkeypatch: pytest.MonkeyPatch) -> None:
    site = Site()
    jobs, _ = sitemaps.read_site("careers.acme.com", site, limit=1)
    pages = [u for u in site.asked if "/jobs/" in u]
    assert len(pages) == 1 and len(jobs) == 1
    monkeypatch.setattr(sitemaps, "AT_ONCE", 1)
    site = Site()
    site.answers[f"{SITE}/jobs/101-python-developer"] = PostingError(
        "the site blocked the request (HTTP 429)"
    )
    jobs, _ = sitemaps.read_site("careers.acme.com", site)
    assert jobs == [] and not any("102" in u or "104" in u for u in site.asked)
    site = Site()
    site.answers[f"{SITE}/robots.txt"] = PostingError("the site blocked the request (HTTP 403)")
    with pytest.raises(sitemaps.Stopped):
        sitemaps.read_site("careers.acme.com", site)


def test_add_a_careers_site_by_its_link() -> None:
    [found] = discover.find_from_text("https://careers.acme.com/", Site())
    assert (found.portal, found.slug, found.name) == ("sitemap", "careers.acme.com", "Acme Corp")
    assert found.label() == "Acme Corp (careers site)"
    empty = Site()
    empty.answers[f"{SITE}/sitemap-jobs.xml"] = "<urlset></urlset>"
    with pytest.raises(LookupError, match="sitemap"):
        discover.find_from_text("https://careers.acme.com/", empty)


def test_explore_reads_a_careers_site_once_a_day(home: Path) -> None:
    (home / "config.yaml").write_text(
        "search_terms: [python developer]\ncompanies: [sitemap:careers.acme.com]\n"
    )
    cfg = config.load(home)
    store = explore.ListingStore(explore.store_path(cfg))
    site = Site()
    explore.refresh(cfg, store, fetch=site, sources=["portals"])
    titles = sorted(r["title"] for r in store.rows())
    assert titles == ["Go Developer", "Python Developer"]
    site.asked.clear()
    explore.refresh(cfg, store, fetch=site, sources=["portals"])  # the same day
    assert not any("careers.acme.com" in u for u in site.asked)
    store.close()
