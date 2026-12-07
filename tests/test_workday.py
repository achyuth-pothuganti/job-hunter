"""Workday: searched on its side, its own filters, details for titles you keep, job ids."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from jobhunt import config, discover, explore, sources
from jobhunt.posting import PostingError
from jobhunt.sources import Wanted

API = "https://acme.wd1.myworkdayjobs.com/wday/cxs/acme/Careers"
FACETS = [
    {"facetParameter": "locationMainGroup", "values": [
        {"facetParameter": "locations", "descriptor": "Locations", "values": [
            {"descriptor": "Remote, USA", "id": "loc-remote", "count": 9}]}]},
    {"facetParameter": "remoteType", "descriptor": "Remote Type", "values": [
        {"descriptor": "Remote", "id": "rt-remote", "count": 30},
        {"descriptor": "Non-Remote", "id": "rt-no", "count": 70}]},
    {"facetParameter": "workerSubType", "descriptor": "Worker Type", "values": [
        {"descriptor": "Regular", "id": "ws-regular", "count": 80},
        {"descriptor": "Contingent Worker", "id": "ws-contract", "count": 20}]},
]  # fmt: skip


class Site:
    """A fake Workday site with `n` jobs per search text; records every request."""

    def __init__(self, n: int = 25, facets: bool = True) -> None:
        self.n, self.facets = n, facets
        self.lists: list[dict[str, Any]] = []
        self.details: list[str] = []

    def __call__(self, url: str, data: Any = None) -> str:
        if url == f"{API}/jobs":
            self.lists.append(data)
            text, offset = data["searchText"], data["offset"]
            titles = [f"{text.title()} Developer {i}" for i in range(self.n)]
            titles[1] = "Junior " + titles[1]
            rows = [
                {"title": t, "externalPath": f"/job/US-TX/{t.replace(' ', '-')}_JR{text}{i}",
                 "locationsText": "2 Locations", "postedOn": "Posted 30+ Days Ago"}
                for i, t in enumerate(titles)
            ][offset : offset + 20]  # fmt: skip
            if offset == 0:  # one job posted in a second place: same id
                rows.append({**rows[0], "externalPath": rows[0]["externalPath"].replace(
                    "US-TX", "US-Remote")})  # fmt: skip
            page: dict[str, Any] = {"jobPostings": rows, "total": self.n if offset == 0 else 0}
            if offset == 0 and self.facets:
                page["facets"] = FACETS
            return json.dumps(page)
        if url.startswith(f"{API}/job/"):
            self.details.append(url)
            return json.dumps({"jobPostingInfo": {
                "jobDescription": "<p>Python services, a 6 month contract position.</p>",
                "location": "Remote", "timeType": "Full time", "startDate": "2026-12-01",
                "country": {"descriptor": "United States of America"},
                "remoteType": "Remote"}})  # fmt: skip
        raise PostingError("the page answered HTTP 404")


def test_workday_searches_for_your_words_with_its_own_filters() -> None:
    site = Site()
    pauses: list[float] = []
    wanted = Wanted(words=("python", "django"), remote=True, skip_titles=("junior",))
    jobs = sources.workday("acme/wd1/Careers", site, wanted=wanted, sleep=pauses.append)
    texts = [(d["searchText"], d["offset"], bool(d["appliedFacets"])) for d in site.lists]
    # The first page is read, then asked again with the site's own remote filter.
    assert texts[:3] == [("python", 0, False), ("python", 0, True), ("python", 20, True)]
    assert site.lists[1]["appliedFacets"] == {"remoteType": ["rt-remote"]}
    assert {t for t, _, _ in texts} == {"python", "django"}
    assert len(jobs) == 50  # 25 a search; the same job posted twice counts once
    # Details: every new job whose title your rules keep (not "Junior ..."), up to the cap.
    assert len(site.details) == sources.WORKDAY_DETAILS
    assert not any("Junior" in u for u in site.details)
    assert len(pauses) == len(site.lists) + len(site.details) - 1
    assert all(p == sources.WORKDAY_PAUSE for p in pauses)
    py = next(j for j in jobs if j.title == "Python Developer 0")
    assert py.description == "Python services, a 6 month contract position."
    assert py.location == "Remote, United States of America (Remote)" and py.remote
    assert py.date_posted == "2026-12-01" and py.job_type == "contract"
    plain = next(j for j in jobs if j.title == "Junior Python Developer 1")
    assert plain.description == "" and plain.location == "2 Locations"


def test_workday_details_stop_at_too_many_requests() -> None:
    class Busy(Site):
        def __call__(self, url: str, data: Any = None) -> str:
            if url.startswith(f"{API}/job/") and len(self.details) >= 3:
                self.details.append(url)
                raise PostingError("the site blocked the request (HTTP 429)")
            return super().__call__(url, data)

    site = Busy(facets=False)
    jobs = sources.workday("acme/wd1/Careers", site, wanted=Wanted(words=("python",)))
    assert len(site.details) == 4 and len(jobs) == 25  # all listed; details stop at the 429
    assert sum(1 for j in jobs if j.description) == 3


def test_workday_stops_at_200_matching_jobs() -> None:
    site = Site(n=500, facets=False)
    jobs = sources.workday("acme/wd1/Careers", site, wanted=Wanted(words=("python", "go")))
    assert len(jobs) == sources.WORKDAY_MAX
    python = [d["offset"] for d in site.lists if d["searchText"] == "python"]
    assert max(python) < 200 and len(python) == 10  # 20 a page, a pause between pages


def test_workday_facets_need_a_wish() -> None:
    assert sources._workday_facets(FACETS, Wanted()) == {}
    both = sources._workday_facets(FACETS, Wanted(remote=True, contract=True))
    # The site's Remote Type filter, not a location that happens to be called "Remote".
    assert both == {"remoteType": ["rt-remote"], "workerSubType": ["ws-contract"]}
    only_places = [f for f in FACETS if f["facetParameter"] == "locationMainGroup"]
    assert sources._workday_facets(only_places, Wanted(remote=True)) == {
        "locations": ["loc-remote"]
    }


def test_workday_dates_and_ids() -> None:
    day = datetime(2026, 12, 7, tzinfo=UTC)
    assert sources._workday_posted("Posted Today", day) == "2026-12-07"
    assert sources._workday_posted("Posted Yesterday", day) == "2026-12-06"
    assert sources._workday_posted("Posted 5 Days Ago", day) == "2026-12-02"
    assert sources._workday_posted("Posted 30+ Days Ago", day) == "2026-11-07"
    assert sources._workday_posted("", day) is None
    assert sources.workday_id("/job/Santa-Clara/Senior-Engineer_JR2031271") == "JR2031271"
    assert sources.workday_id("/job/US/Engineer_R-12345-1/") == "R-12345-1"
    assert sources.workday_id("/job/US/no-id-here") == ""


def test_wanted_from_your_settings(home: Path) -> None:
    cfg = config.load(home)
    cfg.search_terms = ["senior python developer", "django engineer", "aws", "react"]
    cfg.remote_only, cfg.job_type, cfg.exclude_title_words = True, "contract", ["junior", "vp"]
    w = sources.wanted_from(cfg)
    assert w.words == ("python", "django", "aws") and w.remote and w.contract
    assert w.title_ok("Python Developer") and not w.title_ok("Junior Python Developer")


def test_explore_dedupes_workday_jobs_by_id(tmp_path: Path) -> None:
    store = explore.ListingStore(tmp_path / "explore.db")
    base = "https://acme.wd1.myworkdayjobs.com/Careers/job"

    def wd(path: str, key: str) -> explore.Listing:
        return explore._finish(explore.Listing(url=f"{base}/{path}", source="portals",
                                               title="Software Engineer", company="Acme",
                                               job_key=key))  # fmt: skip

    board = explore._finish(explore.Listing(url="https://www.indeed.com/viewjob?jk=1",
                                            source="indeed", title="Software Engineer",
                                            company="Acme"))  # fmt: skip
    assert store.save([board]) == (1, 0)
    # Two different jobs with the same title: both kept. The first takes over Indeed's copy.
    assert (
        store.save([wd("US/SE_JR1", "workday:acme:jr1"), wd("US/SE_JR2", "workday:acme:jr2")])[0]
        == 1
    )
    # The same job posted in another place: the same id, so the same listing.
    assert store.save([wd("Remote/SE_JR1", "workday:acme:jr1")]) == (0, 1)
    rows = store.rows()
    assert len(rows) == 2 and {r["source"] for r in rows} == {"portals"}
    store.close()


def test_only_timeouts_5xx_and_429_are_asked_again() -> None:
    def failing(message: str) -> tuple[Any, list[str]]:
        tries: list[str] = []

        def fetch(url: str) -> str:
            tries.append(url)
            raise PostingError(message)

        return discover.polite(fetch), tries

    for message, retried in [
        ("the page answered HTTP 404", False),
        ("the site blocked the request (HTTP 403)", False),
        ("couldn't reach the page (ConnectionError)", False),
        ("the page answered HTTP 503", True),
        ("couldn't reach the page (ReadTimeout)", True),
        ("the site blocked the request (HTTP 429)", True),
    ]:
        get, tries = failing(message)
        with pytest.raises(PostingError):
            get("https://api.lever.co/v0/postings/acme")
        assert len(tries) == (discover.RETRIES + 1 if retried else 1), message
