"""Students' lists: the internship and new-grad lists on GitHub, a New grad job type and
the internship term filter. Made-up entries in the lists' own layout; no network."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from test_web import board  # noqa: F401  (fixture)

from jobhunt import config, explore, ranking
from jobhunt.explore import Filters

DAY = 1796688000  # 2026-12-08 (UTC)


def entry(n: int, **extra: Any) -> dict[str, Any]:
    return {
        "source": "Simplify", "category": "Software", "company_name": f"Co{n}",
        "id": f"id-{n}", "title": f"Software Engineer Intern {n}", "active": True,
        "terms": ["Summer 2027"], "date_updated": DAY, "date_posted": DAY,
        "url": f"https://boards.greenhouse.io/co{n}/jobs/{n}", "locations": ["Atlanta, GA"],
        "company_url": "", "is_visible": True, "sponsorship": "Other",
        "degrees": ["Bachelor's"], **extra,
    }  # fmt: skip


INTERNS = [
    entry(1),
    entry(2, sponsorship="Does Not Offer Sponsorship", terms=["Fall 2026", "Spring 2027"]),
    entry(3, active=False),  # closed: left out
    entry(4, is_visible=False),  # hidden by the list: left out
    entry(5, sponsorship="U.S. Citizenship is Required", terms=["N/A"],
          locations=["Austin, TX", "Boston, MA", "Denver, CO", "Miami, FL", "Reno, NV"]),
]  # fmt: skip
NEW_GRAD = [
    {k: v for k, v in entry(9, title="Software Engineer I", category="AI/ML/Data").items()
     if k != "terms"},
]  # fmt: skip


class Lists:
    def __init__(self) -> None:
        self.urls: list[str] = []

    def __call__(self, url: str, **_: Any) -> str:
        self.urls.append(url)
        if "Summer2026-Internships" in url:
            return json.dumps(INTERNS)
        if "New-Grad-Positions" in url:
            return json.dumps(NEW_GRAD)
        raise AssertionError(url)


def test_the_lists_become_listings(home: Path) -> None:
    web = Lists()
    got = explore.student_lists(config.load(home), web)
    assert [x.company for x in got] == ["Co1", "Co2", "Co5", "Co9"]
    assert web.urls == [u for _, u in explore.STUDENT_LISTS]
    one, two, five, nine = got
    assert one.job_type == "Internship, Summer 2027" and one.posted == "2026-12-08"
    assert one.url == "https://boards.greenhouse.io/co1/jobs/1" and one.source == "students"
    assert "SimplifyJobs" in one.description and "sponsor" not in one.description
    assert "does not offer visa sponsorship" in two.description
    assert five.location == "Austin, TX, Boston, MA, Denver, CO, Miami, FL and 1 more"
    assert five.job_type == "Internship"  # "N/A" is not a term
    assert nine.job_type == "New grad" and "(AI/ML/Data)" in nine.description


def test_job_types_and_terms() -> None:
    def kinds(title: str, job_type: str = "") -> list[str]:
        return ranking.kinds(job_type, title, "")

    assert "newgrad" in kinds("Software Engineer, New Grad 2027")
    assert "newgrad" in kinds("Software Engineer I", "New grad")
    assert "newgrad" in kinds("Entry-Level Data Analyst")
    assert "newgrad" not in kinds("Graduate Research Assistant") + kinds("Senior Engineer")
    assert explore._terms("Internship, Summer 2027", "SWE Intern") == " summer-2027 "
    assert explore._terms("", "Software Intern (Fall '26 / Spring 2027)") == (
        " fall-2026 spring-2027 "
    )
    assert explore._terms("", "Summer Intern") == " "  # no year: not a term
    assert explore.term_choices(date(2026, 12, 8))[:2] == ["spring-2026", "summer-2026"]


def test_explore_filters_students_lists(home: Path, tmp_path: Path) -> None:
    cfg = config.load(home)
    store = explore.ListingStore(tmp_path / "explore.db")
    report = explore.refresh(cfg, store, fetch=Lists(), sources=["students"], find_more=False)
    assert report.per_source == {"students": 4} and not report.errors
    today = date(2026, 12, 8)
    got = store.search(Filters(term=["summer-2027"]), today=today)
    assert sorted(r["company"] for r in got["items"]) == ["Co1"]
    assert got["items"][0]["terms"] == ["summer-2027"]
    assert got["facets"]["term"]["summer-2027"] == 1 and got["facets"]["term"]["fall-2026"] == 1
    either = store.search(Filters(term=["summer-2027", "spring-2027"]), today=today)
    assert either["total"] == 2
    odd = Filters.from_dict({"term": ["summer-2027'--", "summer"]})
    assert odd.term == [] and store.search(odd, today=today)["total"] == 4  # ignored
    assert store.search(Filters(kind=["newgrad"]), today=today)["items"][0]["company"] == "Co9"
    assert store.search(Filters(kind=["internship"]), today=today)["total"] == 3
    # The lists' own "does not sponsor" and "citizens only" feed the visa filter.
    kept = store.search(Filters(hide_no_sponsor=True), today=today)
    assert sorted(r["company"] for r in kept["items"]) == ["Co1", "Co9"]
    store.close()


def test_explore_page_offers_it(board: Any) -> None:  # noqa: F811
    _, c, _ = board
    meta = c.get("/api/explore")
    assert meta["sources"]["students"] == "Internship & new-grad lists"
    got = c.post("/api/explore/search", {"term": ["summer-2027"], "kind": ["newgrad"]})
    assert got["total"] == 0 and "term" in got["facets"]


def test_search_sees_what_another_process_saved(tmp_path: Path) -> None:
    """The board keeps one connection open; listings saved by another process (the alerts
    check, a refresh from the terminal) must show up without a restart."""
    board_side = explore.ListingStore(tmp_path / "explore.db")
    other = explore.ListingStore(tmp_path / "explore.db")
    assert board_side.search(Filters(), known=["Co1"])["total"] == 0
    other.save([explore._finish(explore.Listing(url="https://x.io/1", source="dice",
                                                title="Engineer", company="Co1"))])  # fmt: skip
    assert board_side.search(Filters())["total"] == 1
    other.close()
    board_side.close()
