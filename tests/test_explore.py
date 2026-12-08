"""Explore: many listings from free sources (and Adzuna on a strict budget), no AI."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from test_web import board  # noqa: F401  (fixture)

from jobhunt import config, discover, explore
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
        {"jobTitle": "Junior Python Developer", "companyName": "Zeta Labs",
         "url": "https://jobicy.com/jobs/2", "jobType": ["Contract"], "jobGeo": "USA",
         "pubDate": "2026-12-01 10:00:00",
         "jobDescription": "<a href='https://jobs.ashbyhq.com/zeta-labs/9f1c'>Apply</a>"},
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


GH = "https://boards-api.greenhouse.io/v1/boards"
BOARDS: dict[str, Any] = {
    # Acme is on Greenhouse under its own name: found by name.
    f"{GH}/acme": {"name": "Acme"},
    f"{GH}/acme/jobs?content=true": {"jobs": [
        {"title": "Python Engineer", "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
         "location": {"name": "Remote, US"}, "content": "&lt;p&gt;Django at Acme&lt;/p&gt;",
         "first_published": "2026-12-04T10:00:00Z"},
        {"title": "Sales Representative", "absolute_url": "https://boards.greenhouse.io/acme/jobs/2",
         "location": {"name": "Remote"}, "content": "Sell"},
    ]},
    # Employ Vision is on Lever: no name there, but its postings say who they are.
    "https://api.lever.co/v0/postings/employvision?mode=json&limit=5": [
        {"text": "Python Dev", "descriptionPlain": "Employ Vision is hiring."}],
    "https://api.lever.co/v0/postings/employvision?mode=json": [
        {"text": "Python Dev", "descriptionPlain": "Employ Vision is hiring.",
         "hostedUrl": "https://jobs.lever.co/employvision/1", "workplaceType": "remote",
         "categories": {"commitment": "Contract"}}],
    # A different company that happens to use the name "quantum": not QUANTUM LLC.
    "https://apply.workable.com/api/v1/widget/accounts/quantum": {
        "name": "Quantum Computing Co", "jobs": []},
    # Zeta Labs is linked from a listing.
    "https://api.ashbyhq.com/posting-api/job-board/zeta-labs": {"jobs": []},
    "https://api.ashbyhq.com/posting-api/job-board/zeta-labs?includeCompensation=true": {
        "jobs": [{"title": "Backend Engineer", "jobUrl": "https://jobs.ashbyhq.com/zeta-labs/1",
                  "workplaceType": "Remote", "descriptionPlain": "Python"}]},
}  # fmt: skip
ATS_HOSTS = ("greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "smartrecruiters.com")


class Web:
    """Fake job sites; records every address asked for."""

    def __init__(self) -> None:
        self.urls: list[str] = []
        self.adzuna_status = 200
        self.adzuna_full = False
        self.boards = dict(BOARDS)
        self.limited: set[str] = set()  # addresses (or parts) answering 429

    def __call__(self, url: str) -> str:
        self.urls.append(url)
        if any(h in url for h in ATS_HOSTS):
            if any(h in url for h in self.limited):
                raise PostingError("the site blocked the request (HTTP 429)")
            if url in self.boards:
                return json.dumps(self.boards[url])
            if "smartrecruiters" in url:
                return json.dumps({"totalFound": 0, "content": []})
            raise PostingError("the page answered HTTP 404")
        if "acme.example/careers" in url:
            return '<a href="https://boards.greenhouse.io/acme">Open roles</a>'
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


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(discover, "RETRY_PAUSE", 0)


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
    # Nothing is dropped: flags let you filter on the page.
    assert not rows["Marketing Manager"]["software"] and rows["Marketing Manager"]["excluded"] == ""
    junior = rows["Junior Python Developer"]
    assert junior["software"] and "junior" in junior["excluded"] and report.hidden == 1
    assert explore.wanted(rows["Senior Python Engineer"], cfg) and not explore.wanted(junior, cfg)
    senior = rows["Senior Python Engineer"]
    assert senior["contract"] and senior["remote"] and senior["us_ok"]
    assert senior["salary"] == "$90-$110 hourly" and senior["posted"] == "2026-12-07"
    assert not rows["Django Developer"]["us_ok"]  # Germany only
    dice = rows["Python Developer || 100% Remote"]
    assert dice["contract"] and dice["text_len"] == 0
    assert not rows["Java Lead"]["remote"]
    assert not any("adzuna" in u for u in web.urls)  # never without asking
    # The same postings again: nothing new, and nothing is stored twice.
    count = len(store.rows())
    again = explore.refresh(cfg, store, fetch=web)
    assert again.new == 0 and len(store.rows()) == count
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
    assert state["count"] == 0 and state["adzuna"]["ready"] is False
    assert "listings" not in state  # never all at once: pages of 50 from /search
    assert state["has_resume"] is True
    c.post("/api/explore/refresh", {"adzuna": True})  # no key: Adzuna is simply skipped
    b.tasks.wait()
    assert b.tasks.current.state == "done", b.tasks.current.messages
    page = c.post("/api/explore/search", {"limit": 100})
    rows = page["items"]
    assert rows and page["total"] == len(rows) and all(r["job_id"] is None for r in rows)
    assert all(r["match"] is not None for r in rows)  # scored against your resume
    pick = next(r for r in rows if r["source"] == "dice")
    assert "description" in c.get(f"/api/explore/{pick['id']}")
    c.post("/api/explore/add", {"ids": [pick["id"]]})
    b.tasks.wait()
    assert b.tasks.current.state == "done", b.tasks.current.messages
    [job] = b.app.store.list()
    assert job.fit is not None and job.search == "Explore (Dice)"
    assert job.description and len(job.description) > 200  # read in full from the page
    after = {r["id"]: r for r in c.post("/api/explore/search", {"limit": 100})["items"]}
    assert after[pick["id"]]["job_id"] == job.id
    hidden = c.post("/api/explore/search", {"limit": 100, "hide_board": True})
    assert (
        hidden["total"] == page["total"] - 1 and hidden["facets"]["hide_board"] == hidden["total"]
    )
    # The key goes in, never comes back out.
    saved = c.post("/api/adzuna", {"app_id": "abcd1234", "app_key": "x" * 32})
    assert saved == c.get("/api/adzuna") and "x" * 32 not in json.dumps(saved)
    assert saved["app_id_end"] == "1234" and saved["calls_left"] == 25
    assert c.call("POST", "/api/adzuna", {"app_key": "<script>"})[0] == 400


# --- company career pages ---------------------------------------------------------------


def test_links_and_name_guesses() -> None:
    text = (
        "Apply: https://boards.greenhouse.io/acme/jobs/1 or "
        "https://job-boards.greenhouse.io/embed/job_app?for=beta&token=1, "
        "https://jobs.lever.co/Gamma-Co/abc, https://apply.workable.com/delta/j/ABC, "
        "https://jobs.smartrecruiters.com/BoschGroup/123, https://apply.workable.com/j/ABC12, "
        "https://jobs.eu.lever.co/euonly/1"
    )
    assert discover.links_in(text) == [
        ("greenhouse", "acme"), ("greenhouse", "beta"), ("lever", "gamma-co"),
        ("workable", "delta"), ("smartrecruiters", "boschgroup"),
    ]  # fmt: skip
    assert discover.slug_guesses("Acme Data, Inc.") == [
        "acmedata", "acme-data", "acmedatainc", "acme-data-inc",
    ]  # fmt: skip
    assert discover.slug_guesses("Palantir Technologies")[2] == "palantir"
    assert discover.same_company("AcmeData", "Acme Data LLC")
    assert discover.same_company("Palantir", "Palantir Technologies Inc.")
    assert not discover.same_company("AI", "Labs")
    assert not discover.same_company("Quantum Computing Co", "QUANTUM LLC")
    assert discover.named_in("Employ Vision", ["At employ-vision we..."])
    assert not discover.worth_trying("Confidential") and not discover.worth_trying("J")


def test_refresh_finds_career_pages(cfg: config.Config) -> None:
    store = explore.ListingStore(explore.store_path(cfg))
    web = Web()
    report = explore.refresh(cfg, store, fetch=web)
    watched = {(c["portal"], c["slug"]): c for c in store.companies()}
    assert set(watched) == {
        ("greenhouse", "acme"),
        ("lever", "employvision"),
        ("ashby", "zeta-labs"),
    }
    assert watched["ashby", "zeta-labs"]["via"] == "link"
    assert watched["greenhouse", "acme"]["via"] == "name"
    assert watched["greenhouse", "acme"]["name"] == "Acme"
    assert watched["greenhouse", "acme"]["jobs"] == 2
    assert "Acme (Greenhouse)" in report.text() and report.per_source["portals"] == 4
    titles = {r["title"]: r for r in store.rows() if r["source"] == "portals"}
    assert set(titles) == {
        "Python Engineer",
        "Python Dev",
        "Backend Engineer",
        "Sales Representative",
    }
    assert not titles["Sales Representative"]["software"]
    assert titles["Python Dev"]["contract"] and titles["Python Dev"]["remote"]
    # A miss is remembered for 30 days.
    quantum = "https://apply.workable.com/api/v1/widget/accounts/quantum"
    assert web.urls.count(quantum) == 1
    again = explore.refresh(cfg, store, fetch=web)
    assert web.urls.count(quantum) == 1 and again.discovered == []
    # A site that keeps saying "too many requests" is asked again (twice), then left alone for
    # the rest of the refresh; those names aren't remembered as misses.
    store._conn.execute("DELETE FROM probes")
    web.limited = {"smartrecruiters.com"}
    web.urls.clear()
    explore.refresh(cfg, store, fetch=web)
    asked = sum("smartrecruiters" in u for u in web.urls)
    tries = discover.RETRIES + 1
    assert tries <= asked <= 2 * tries  # Beta and QUANTUM may both be mid-request when it trips
    assert "beta" not in store.probed_since("2000-01-01")
    web.limited = set()
    # Removed by you: never added back by a refresh.
    store.ignore("greenhouse", "acme")
    store._conn.execute("DELETE FROM probes")
    explore.refresh(cfg, store, fetch=web)
    assert ("greenhouse", "acme") not in {(c["portal"], c["slug"]) for c in store.companies()}
    store.close()


def test_discovery_has_limits(cfg: config.Config) -> None:
    store = explore.ListingStore(explore.store_path(cfg))
    web = Web()
    names = [f"Company Number {n}" for n in range(100)]
    got = discover.discover(store, names=names, texts=[], fetch=web, names_limit=60)
    assert got.tried == 60 and got.found == []
    asked = {u.split("/")[-1].split("?")[0] for u in web.urls if "greenhouse" in u}
    assert len(asked) == 120  # two guesses for each of 60 names
    got = discover.discover(store, names=names, texts=[], fetch=web, names_limit=60)
    assert got.tried == 40  # the first 60 are remembered
    store.close()


def test_polite_fetch_limits_each_site() -> None:
    import threading
    import time

    busy: dict[str, int] = {}
    most: dict[str, int] = {}
    lock = threading.Lock()
    tries: list[str] = []

    def slow(url: str) -> str:
        host = url.split("/")[2]
        with lock:
            busy[host] = busy.get(host, 0) + 1
            most[host] = max(most.get(host, 0), busy[host])
            tries.append(url)
        time.sleep(0.02)
        with lock:
            busy[host] -= 1
        if url.endswith("/limited") and tries.count(url) == 1:
            raise PostingError("the site blocked the request (HTTP 429)")
        return "ok"

    get = discover.polite(slow)
    urls = [f"https://apply.workable.com/x/{n}" for n in range(6)]
    urls += [f"https://api.lever.co/x/{n}" for n in range(12)]
    threads = [threading.Thread(target=get, args=(u,)) for u in urls]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert most["apply.workable.com"] == 1 and most["api.lever.co"] <= 4
    assert get("https://api.lever.co/limited") == "ok"  # asked again after a pause


def test_company_endpoints(board: Any) -> None:  # noqa: F811
    b, c, _ = board
    b._fetch = Web()
    assert c.get("/api/companies")["companies"] == []
    c.post("/api/companies", {"text": "https://acme.example/careers"})  # links to Greenhouse
    b.tasks.wait()
    assert b.tasks.current.state == "done", b.tasks.current.messages
    c.post("/api/companies", {"text": "Employ Vision"})
    b.tasks.wait()
    assert b.tasks.current.state == "done", b.tasks.current.messages
    rows = {x["slug"]: x for x in c.get("/api/companies")["companies"]}
    assert rows["acme"]["name"] == "Acme" and rows["acme"]["via"] == "you"
    assert rows["employvision"]["portal"] == "lever"
    assert c.get("/api/explore")["companies_watched"] == 2
    c.post("/api/companies", {"text": "Quantum LLC"})  # the board is someone else's
    b.tasks.wait()
    assert b.tasks.current.state == "error"
    assert "Couldn't find" in b.tasks.current.messages[-1]
    left = c.post("/api/companies/remove", {"portal": "greenhouse", "slug": "acme"})
    assert [x["slug"] for x in left["companies"]] == ["employvision"]
    b.cfg.companies = ["lever:employvision"]
    assert (
        c.call("POST", "/api/companies/remove", {"portal": "lever", "slug": "employvision"})[0]
        == 409
    )
    assert c.get("/api/companies")["companies"][0]["via"] == "config"


def test_us_places_count_as_open_to_us() -> None:
    for place in ("Dallas, Texas", "Austin, TX", "Remote", "", "New York, New York", "USA"):
        assert explore.open_to_us(place), place
    for place in ("Germany", "Toronto, ON", "London, United Kingdom", "Berlin, Berlin"):
        assert not explore.open_to_us(place), place


def test_summary_counts_every_new_company() -> None:
    report = explore.RefreshReport(
        new=1, discovered=["Zoox (Lever)", "Wayve (Ashby)"],
        from_crawl={"paylocity": 8, "ashby": 7, "greenhouse": 0},
    )  # fmt: skip
    text = report.text()
    assert "found 17 new company career page(s): Zoox (Lever), Wayve (Ashby), " in text
    assert "8 from Common Crawl (paylocity), 7 from Common Crawl (ashby)" in text
    assert "greenhouse" not in text
    many = explore.RefreshReport(discovered=[f"C{i}" for i in range(10)])
    assert "found 10 new company career page(s): C0, " in many.text() and "2 more" in many.text()
