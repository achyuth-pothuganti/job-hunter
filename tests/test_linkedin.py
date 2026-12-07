"""LinkedIn and Indeed through JobSpy (fake scrapers only): limits, our own checks, 429."""

from __future__ import annotations

import logging
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from jobhunt import config, search, settings_file
from jobhunt.search import find_jobs

TODAY = date.today()


def row(n: int, **kw: Any) -> dict[str, Any]:
    base = {
        "site": "linkedin",
        "job_url": f"https://www.linkedin.com/jobs/view/{n}",
        "title": f"Python Developer {n}",
        "company": "Acme",
        "location": "Remote, US",
        "is_remote": True,
        "job_type": "contract",
        "date_posted": TODAY.isoformat(),
        "description": "Python contract role, fully remote.",
    }
    return base | kw


class Scrape:
    """Records every call; LinkedIn and the other sites can answer differently."""

    def __init__(self, linkedin: Any = None, others: Any = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.linkedin = linkedin if linkedin is not None else (lambda kw: [row(1)])
        self.others = others if others is not None else (lambda kw: [])

    def __call__(self, **kw: Any) -> list[dict[str, Any]]:
        self.calls.append(kw)
        answer = self.linkedin if kw["site_name"] == ["linkedin"] else self.others
        return answer(kw)

    def linkedin_calls(self) -> list[dict[str, Any]]:
        return [c for c in self.calls if c["site_name"] == ["linkedin"]]


@pytest.fixture
def cfg(home: Path) -> config.Config:
    c = config.load(home)
    c.search_terms, c.locations = ["python developer"], ["United States"]
    c.sites, c.remote_only, c.job_type, c.hours_old = ["indeed", "linkedin"], True, "contract", 72
    c.exclude_title_words = []
    return c


def test_linkedin_never_mixes_the_age_filter_with_job_type_or_remote(cfg: config.Config) -> None:
    scrape = Scrape()
    find_jobs(cfg, scrape=scrape)
    [other] = [c for c in scrape.calls if c["site_name"] == ["indeed"]]
    assert other["hours_old"] == 72 and other["is_remote"] and other["job_type"] == "contract"
    [li] = scrape.linkedin_calls()
    assert li["hours_old"] == 72
    assert "job_type" not in li and "is_remote" not in li and "easy_apply" not in li
    assert li["results_wanted"] <= search.LINKEDIN_RESULTS and li["fetch_description"] is True


def test_linkedin_results_are_checked_again_with_our_rules(cfg: config.Config) -> None:
    old = (TODAY - timedelta(days=10)).isoformat()
    rows = [
        row(1),
        row(2, date_posted=old),
        row(3, location="London, England", is_remote=False),
        row(4, location="Austin, TX", is_remote=False, description="On-site in Austin."),
        row(5, job_type="fulltime", description="A permanent role."),
        row(1),  # the same job twice
    ]
    report = find_jobs(cfg, scrape=Scrape(linkedin=lambda kw: rows))
    assert [j.url for j in report.kept] == ["https://www.linkedin.com/jobs/view/1"]
    assert report.dropped == {
        "older than 72 hours": 1,
        "not in the US": 1,
        "not remote": 1,
        "not contract": 1,
    }
    assert report.found == 5


def test_too_old_is_by_day() -> None:
    day = date(2026, 12, 7)
    assert not search.too_old("2026-12-04", 72, day)  # 3 days back is still in
    assert search.too_old("2026-12-03", 72, day)
    assert not search.too_old(None, 72, day) and not search.too_old("soon", 72, day)


def test_a_429_stops_linkedin_but_not_the_other_sites(cfg: config.Config) -> None:
    cfg.search_terms = ["a", "b", "c"]

    def blocked(kw: dict[str, Any]) -> list[dict[str, Any]]:
        logging.getLogger("jobspy.linkedin").error("response status code 429 (blocked)")
        return []

    indeed = [row(9, site="indeed", job_url="https://www.indeed.com/viewjob?jk=9")]
    scrape = Scrape(linkedin=blocked, others=lambda kw: indeed)
    report = find_jobs(cfg, scrape=scrape)
    assert len(scrape.linkedin_calls()) == 1  # no retry, no more terms
    assert search.LINKEDIN_BLOCKED in report.errors
    assert {j.url for j in report.kept} == {"https://www.indeed.com/viewjob?jk=9"}
    assert len([c for c in scrape.calls if c["site_name"] == ["indeed"]]) == 3


def test_a_429_raised_also_stops_linkedin(cfg: config.Config) -> None:
    cfg.search_terms = ["a", "b"]

    def boom(kw: dict[str, Any]) -> list[dict[str, Any]]:
        raise RuntimeError("HTTP 429 Too Many Requests")

    scrape = Scrape(linkedin=boom)
    report = find_jobs(cfg, scrape=scrape)
    assert len(scrape.linkedin_calls()) == 1 and search.LINKEDIN_BLOCKED in report.errors


def test_at_most_eight_linkedin_searches_with_a_pause(
    cfg: config.Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg.search_terms = [f"term {n}" for n in range(5)]
    cfg.locations = ["United States", "Remote"]
    pauses: list[float] = []
    monkeypatch.setattr(search, "LINKEDIN_PAUSE", (3.0, 6.0))
    errors: list[str] = []
    scrape = Scrape()
    got = list(search.linkedin_rows(cfg, scrape, errors, sleep=pauses.append))
    assert len(scrape.calls) == 8 == len(got)
    assert len(pauses) == 7 and all(3.0 <= p <= 6.0 for p in pauses)
    assert any("only the first 8 of 10" in e for e in errors)


def test_settings_page_can_turn_linkedin_on(home: Path) -> None:
    cfg = settings_file.save(home, {"sites": ["indeed", "LinkedIn", "dice"]})
    assert cfg.sites == ["indeed", "linkedin", "dice"]
    with pytest.raises(ValueError, match="sites"):
        settings_file.save(home, {"sites": ["monster"]})
    with pytest.raises(ValueError, match="sites"):
        settings_file.save(home, {"sites": []})
    assert "# also possible" in (home / "config.yaml").read_text()  # comments kept


# --- Explore ------------------------------------------------------------------------------


def explore_web(url: str, data: Any = None) -> str:
    """Fake career pages: Acme's Greenhouse board loads; nothing else exists."""
    import json

    from jobhunt.posting import PostingError

    gh = "https://boards-api.greenhouse.io/v1/boards/acme"
    if url == gh:
        return json.dumps({"name": "Acme"})
    if url.startswith(f"{gh}/jobs"):
        return json.dumps({"jobs": []})
    raise PostingError("the page answered HTTP 404")


def explore_scrape() -> Scrape:
    indeed = [
        row(10, site="indeed", job_url="https://www.indeed.com/viewjob?jk=10",
            title="Python Developer", company="Acme",
            job_url_direct="https://boards.greenhouse.io/acme/jobs/77", min_amount=70.0,
            max_amount=90.0, interval="hourly", currency="USD"),
        row(11, site="indeed", job_url="https://www.indeed.com/viewjob?jk=11",
            title="Go Developer", company="Beta", job_url_direct=float("nan")),
    ]  # fmt: skip
    linkedin = [
        row(20, title="Python Developer", company="Acme"),  # the same job as Indeed's
        row(21, title="Data Engineer", company="Gamma", location="London, England"),
    ]
    return Scrape(linkedin=lambda kw: linkedin, others=lambda kw: indeed)


def test_explore_reads_indeed_by_default_and_linkedin_when_asked(cfg: config.Config) -> None:
    from jobhunt import explore

    store = explore.ListingStore(explore.store_path(cfg))
    scrape = explore_scrape()
    explore.refresh(cfg, store, fetch=explore_web, scrape=scrape, sources=None)
    assert {c["site_name"][0] for c in scrape.calls} == {"indeed"}
    assert scrape.calls[0]["results_wanted"] == 100
    scrape = explore_scrape()
    report = explore.refresh(cfg, store, fetch=explore_web, scrape=scrape, linkedin=True)
    [li] = scrape.linkedin_calls()
    assert li["results_wanted"] == 50 and "job_type" not in li and "is_remote" not in li
    assert report.per_source["indeed"] == 2 and report.per_source["linkedin"] == 2
    rows = {r["title"]: r for r in store.rows()}
    # Kept once (same company and title); everything else is kept, with flags.
    assert sorted(rows) == ["Data Engineer", "Go Developer", "Python Developer"]
    assert rows["Data Engineer"]["us_ok"] == 0 and rows["Data Engineer"]["source"] == "linkedin"
    store.close()


def test_explore_without_indeed(cfg: config.Config) -> None:
    from jobhunt import explore

    store = explore.ListingStore(explore.store_path(cfg))
    scrape = explore_scrape()
    explore.refresh(cfg, store, fetch=explore_web, scrape=scrape, indeed=False)
    assert scrape.calls == []
    explore.refresh(cfg, store, fetch=explore_web)  # a fake fetch and no scraper: no JobSpy
    store.close()


def test_direct_apply_link_is_kept_and_feeds_discovery(cfg: config.Config) -> None:
    from jobhunt import explore

    store = explore.ListingStore(explore.store_path(cfg))
    explore.refresh(cfg, store, fetch=explore_web, scrape=explore_scrape(),
                    sources=["indeed", "portals"])  # fmt: skip
    rows = {r["title"]: r for r in store.rows()}
    listing = store.get(rows["Python Developer"]["id"])
    assert listing is not None
    assert listing.apply_url == "https://boards.greenhouse.io/acme/jobs/77"
    assert listing.as_job().url_direct == "https://boards.greenhouse.io/acme/jobs/77"
    assert listing.salary.startswith("$70-$90 hourly")
    assert store.get(rows["Go Developer"]["id"]).apply_url == ""  # type: ignore[union-attr]
    watched = {(c["portal"], c["slug"]): c["via"] for c in store.companies()}
    assert watched[("greenhouse", "acme")] == "link"  # from the apply link
    assert any(company == "Acme" for company, _ in store.ats_texts())
    store.close()
