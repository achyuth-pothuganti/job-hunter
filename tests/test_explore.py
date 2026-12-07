"""Explore: many listings from free sources (and Adzuna on a strict budget), no AI."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from test_web import board  # noqa: F401  (fixture)

from jobhunt import config, explore
from jobhunt.posting import PostingError

DICE_PAGE = """<div data-testid="job-card" role="article">
<a aria-label="View Details for Python Developer || 100% Remote (0aeb65467fbc3c23e5a93adcbfe0a798)"
   href="/job-detail/7748628c-8e0a-4f7f-a70c-667178fa204c"> </a>
<a href="/company-profile/92db?companyname=Employ%20Vision"><img alt=""></a>
<div>Python Developer || 100% Remote</div><div>Employ Vision</div><div>Remote</div><div>•</div>
<div>5d ago</div><div>Easy Apply</div><div>Contract, Third Party</div><div>70 - 90</div>
</div>
<div data-testid="job-card" role="article">
<a aria-label="View Details for Java Lead (1234567890abcdef1234)"
   href="/job-detail/11111111-2222-3333-4444-555555555555"> </a>
<div>Java Lead</div><div>QUANTUM LLC</div><div>Hybrid in Dallas, Texas</div><div>30+d ago</div>
<div>Full-time</div>
</div>"""

HIMALAYAS = {
    "jobs": [
        {
            "title": "Senior Python Engineer",
            "companyName": "Acme",
            "employmentType": "Contractor",
            "locationRestrictions": ["United States"],
            "minSalary": 90,
            "maxSalary": 110,
            "salaryPeriod": "hourly",
            "currency": "USD",
            "pubDate": 1796606322,
            "description": "<p>Build Django APIs.</p>",
            "applicationLink": "https://himalayas.app/companies/acme/jobs/senior-python",
        },
        {
            "title": "Django Developer",
            "companyName": "Beta",
            "employmentType": "Contractor",
            "locationRestrictions": ["Germany"],
            "pubDate": 1796606322,
            "description": "x",
            "applicationLink": "https://himalayas.app/companies/beta/jobs/django",
        },
    ]
}
JOBICY = {
    "jobs": [
        {"jobTitle": "Marketing Manager", "companyName": "M", "url": "https://jobicy.com/jobs/1",
         "jobType": ["Contract"], "jobGeo": "USA", "pubDate": "2026-12-01 10:00:00"},
        {"jobTitle": "Junior Python Developer", "companyName": "J", "url": "https://jobicy.com/jobs/2",
         "jobType": ["Contract"], "jobGeo": "USA", "pubDate": "2026-12-01 10:00:00"},
        {"jobTitle": "Backend Engineer", "companyName": "Acme",  # same job as on Himalayas
         "url": "https://jobicy.com/jobs/3", "jobType": ["Full-Time"], "jobGeo": "USA",
         "pubDate": "2026-12-01"},
    ]
}  # fmt: skip
ADZUNA = {
    "results": [
        {
            "title": "<strong>Python</strong> Developer",
            "company": {"display_name": "Zed Corp"},
            "location": {"display_name": "Remote, US"},
            "contract_type": "contract",
            "created": "2026-12-05T10:00:00Z",
            "description": "Short teaser about a remote Python contract role.",
            "redirect_url": "https://www.adzuna.com/land/ad/123?se=x",
        }
    ]
}


class Web:
    """Fake job sites; records every address asked for."""

    def __init__(self) -> None:
        self.urls: list[str] = []
        self.adzuna_status = 200
        self.adzuna_full = False

    def __call__(self, url: str) -> str:
        self.urls.append(url)
        if "himalayas.app" in url:
            return json.dumps(HIMALAYAS)
        if "jobicy.com" in url:
            return json.dumps(JOBICY)
        if "remoteok.com" in url:
            return json.dumps([{"legal": "terms"}])
        if "remotive.com" in url:
            return json.dumps({"jobs": []})
        if "dice.com" in url:
            return DICE_PAGE
        if "adzuna.com" in url:
            if self.adzuna_status != 200:
                raise PostingError(f"the site blocked the request (HTTP {self.adzuna_status})")
            if not self.adzuna_full:
                return json.dumps(ADZUNA)
            page = url.split("/search/")[1].split("?")[0]
            one = ADZUNA["results"][0]
            return json.dumps({"results": [
                one | {"title": f"Python Developer {page}-{n}",
                       "redirect_url": f"https://www.adzuna.com/land/ad/{page}{n}"}
                for n in range(50)
            ]})  # fmt: skip
        raise PostingError("unexpected")


@pytest.fixture
def cfg(home: Path) -> config.Config:
    c = config.load(home)
    c.search_terms = ["python developer", "django developer"]  # topics: python, django
    c.exclude_title_words = ["junior"]
    c.remote_only, c.job_type = True, "contract"
    return c


def test_dice_cards() -> None:
    a, b = explore.dice_cards(DICE_PAGE, "python", today=date(2026, 12, 6))
    assert a.title == "Python Developer || 100% Remote" and a.company == "Employ Vision"
    assert (a.location, a.posted, a.salary) == ("Remote", "2026-12-01", "70 - 90")
    assert a.job_type == "Contract, Third Party" and a.remote is True
    assert a.url == "https://www.dice.com/job-detail/7748628c-8e0a-4f7f-a70c-667178fa204c"
    assert b.company == "QUANTUM LLC" and b.location == "Hybrid in Dallas, Texas"
    assert b.posted == "2026-11-06" and b.remote is None and b.salary == ""


def test_refresh_stores_filters_and_dedupes(cfg: config.Config) -> None:
    store = explore.ListingStore(explore.store_path(cfg))
    web = Web()
    report = explore.refresh(cfg, store, fetch=web)
    rows = {r["title"]: r for r in store.rows()}
    assert "Marketing Manager" not in rows  # broad feeds keep software roles only
    assert "Junior Python Developer" not in rows and report.hidden == 1  # your title rule
    senior = rows["Senior Python Engineer"]
    assert senior["contract"] and senior["remote"] and senior["us_ok"]
    assert senior["salary"] == "$90-$110 hourly" and senior["posted"] == "2026-12-07"
    assert not rows["Django Developer"]["us_ok"]  # Germany only
    dice = rows["Python Developer || 100% Remote"]
    assert dice["contract"] and dice["text_len"] == 0
    assert not rows["Java Lead"]["remote"]
    assert not any("adzuna" in u for u in web.urls)  # never without asking
    # The same postings again: nothing new, and nothing is stored twice.
    again = explore.refresh(cfg, store, fetch=web)
    assert again.new == 0 and len(store.rows()) == len(rows)
    item = store.get(senior["id"])
    assert item is not None and "Django APIs" in item.description
    store.close()


def test_old_listings_are_forgotten(cfg: config.Config) -> None:
    store = explore.ListingStore(explore.store_path(cfg))
    item = explore._finish(explore.Listing(url="https://x.io/1", source="dice", title="Dev"))
    store.save([item], today="2026-11-01")
    store.save([], today="2026-11-20")
    assert len(store.rows()) == 1
    store.save([], today="2026-11-23")
    assert store.rows() == []
    store.close()


def test_adzuna_budget_is_never_exceeded(cfg: config.Config) -> None:
    explore.update_adzuna(cfg.root, {"app_id": "abc123", "app_key": "k" * 32, "call_limit": 3})
    assert (cfg.root / "adzuna.json").stat().st_mode & 0o077 == 0
    store = explore.ListingStore(explore.store_path(cfg))
    web = Web()
    web.adzuna_full = True  # 50 results a page: keeps paging
    first = explore.refresh(cfg, store, fetch=web, use_adzuna=True, adzuna_calls=2, sources=[])
    assert first.adzuna_calls == 2
    calls = [u for u in web.urls if "adzuna" in u]
    assert "/search/1?" in calls[0] and "/search/2?" in calls[1]
    assert "what_or=python+django" in calls[0] and "what_and=remote+contract" in calls[0]
    row = next(r for r in store.rows() if r["source"] == "adzuna")
    assert row["title"].startswith("Python Developer") and row["contract"] and row["remote"]
    second = explore.refresh(cfg, store, fetch=web, use_adzuna=True, adzuna_calls=5, sources=[])
    assert second.adzuna_calls == 1  # the budget (3) ran out
    assert explore.load_adzuna(cfg.root).calls_left == 0
    store.close()


def test_adzuna_errors_never_show_the_key(cfg: config.Config) -> None:
    explore.update_adzuna(cfg.root, {"app_id": "abc123", "app_key": "s3cretkey99"})
    store = explore.ListingStore(explore.store_path(cfg))
    web = Web()
    web.adzuna_status = 401
    report = explore.refresh(cfg, store, fetch=web, use_adzuna=True, adzuna_calls=2, sources=[])
    assert report.errors and "activated" in report.errors[0]
    assert "s3cretkey99" not in " ".join(report.errors)
    with pytest.raises(ValueError):
        explore.update_adzuna(cfg.root, {"app_key": "has spaces; drop"})
    store.close()


def test_explore_endpoints(board: Any) -> None:  # noqa: F811
    b, c, _ = board
    b._fetch = Web()
    state = c.get("/api/explore")
    assert state["listings"] == [] and state["adzuna"]["ready"] is False
    c.post("/api/explore/refresh", {"adzuna": True})  # no key: Adzuna is simply skipped
    b.tasks.wait()
    assert b.tasks.current.state == "done", b.tasks.current.messages
    rows = c.get("/api/explore")["listings"]
    assert rows and all(r["job_id"] is None for r in rows)
    pick = next(r for r in rows if r["source"] == "dice")
    assert "description" in c.get(f"/api/explore/{pick['id']}")
    c.post("/api/explore/add", {"ids": [pick["id"]]})
    b.tasks.wait()
    assert b.tasks.current.state == "done", b.tasks.current.messages
    [job] = b.app.store.list()
    assert job.fit is not None and job.search == "Explore (Dice)"
    assert job.description and len(job.description) > 200  # read in full from the page
    after = {r["id"]: r for r in c.get("/api/explore")["listings"]}
    assert after[pick["id"]]["job_id"] == job.id
    # The key goes in, never comes back out.
    saved = c.post("/api/adzuna", {"app_id": "abcd1234", "app_key": "x" * 32})
    assert saved == c.get("/api/adzuna") and "x" * 32 not in json.dumps(saved)
    assert saved["app_id_end"] == "1234" and saved["calls_left"] == 25
    assert c.call("POST", "/api/adzuna", {"app_key": "<script>"})[0] == 400
