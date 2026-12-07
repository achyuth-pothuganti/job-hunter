"""Explore's search runs in SQLite: full-text search, filters with counts, pages, ranking."""

from __future__ import annotations

import random
import sqlite3
import time
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from jobhunt import explore, ranking
from jobhunt.explore import Filters, Listing

TODAY = date(2026, 12, 7)
RESUME: dict[str, Any] = {
    "headline": "Python Developer",
    "experience": [{"title": "Backend Engineer"}],
    "skills": [{"category": "Tech", "items": ["Python", "Django", "AWS", "PostgreSQL"]}],
}


def item(n: int, **kw: Any) -> Listing:
    base: dict[str, Any] = {
        "url": f"https://jobs.example.com/{n}",
        "source": "dice",
        "title": f"Engineer {n}",
        "company": f"Co {n}",
        "posted": "2026-12-06",
    }
    return explore._finish(Listing(**(base | kw)))


@pytest.fixture
def store(tmp_path: Path) -> Any:
    s = explore.ListingStore(tmp_path / "explore.db")
    yield s
    s.close()


def sample(store: Any) -> None:
    store.use_resume(RESUME)
    store.save(
        [
            item(
                1,
                title="Senior Python Developer",
                company="Acme",
                location="Remote",
                job_type="Contract",
                salary="$70 - $90 hourly",
                description="Python, Django and AWS on a contract basis. C2C welcome.",
            ),
            item(
                2,
                title="Java Developer",
                company="Beta Corp",
                location="Hybrid in Dallas, TX",
                job_type="Full-time",
                salary="$120,000 - $150,000",
                posted="2026-11-20",
                description="Spring Boot. 3+ years required.",
            ),
            item(
                3,
                title="Junior Data Analyst",
                company="Gamma",
                location="Berlin, Germany",
                source="himalayas",
                description="Excel and SQL.",
            ),
            item(
                4,
                title="Lead Backend Engineer",
                company="Acme",
                location="Austin, TX",
                source="portals",
                job_type="Contract to hire",
                description="Python and PostgreSQL. W2 only.",
            ),
        ],
        today="2026-12-07",
    )


def titles(result: dict[str, Any]) -> list[str]:
    return [r["title"] for r in result["items"]]


def test_tags_and_resume_match(store: Any) -> None:
    sample(store)
    rows = {r["title"]: r for r in store.search(Filters(), today=TODAY)["items"]}
    py = rows["Senior Python Developer"]
    assert py["workplace"] == "remote" and py["level"] == "senior"
    assert py["kinds"] == ["contract", "c2c"]
    assert rows["Java Developer"]["workplace"] == "hybrid"
    assert (
        rows["Java Developer"]["kinds"] == ["fulltime"] and rows["Java Developer"]["level"] == "mid"
    )
    assert rows["Junior Data Analyst"]["level"] == "junior"
    assert rows["Lead Backend Engineer"]["kinds"] == ["contract", "w2", "c2h"]
    assert py["match"] > rows["Lead Backend Engineer"]["match"] > rows["Java Developer"]["match"]
    assert rows["Junior Data Analyst"]["match"] == 0


def test_search_text_filters_and_counts(store: Any) -> None:
    sample(store)
    both = {"Senior Python Developer", "Lead Backend Engineer"}
    assert set(titles(store.search(Filters(q="pyth"), today=TODAY))) == both
    assert titles(store.search(Filters(q="python w2"), today=TODAY)) == ["Lead Backend Engineer"]
    assert set(titles(store.search(Filters(q="acme"), today=TODAY))) == both
    got = store.search(Filters(workplace=["remote", "hybrid"], kind=["contract"]), today=TODAY)
    assert titles(got) == ["Senior Python Developer"]
    # Counts leave their own filter out: ticking Remote doesn't hide how many are hybrid.
    assert got["facets"]["workplace"]["hybrid"] == 0  # hybrid Java isn't a contract
    assert got["facets"]["kind"]["fulltime"] == 1  # Java, if you picked full-time instead
    assert got["facets"]["kind"]["contract"] == 1
    all_ = store.search(Filters(), today=TODAY)["facets"]
    assert all_["workplace"] == {"remote": 1, "hybrid": 1, "onsite": 2, "none": 0}
    assert all_["level"]["senior"] == 1 and all_["kind"]["c2h"] == 1
    assert all_["days"] == {"0": 4, "1": 3, "3": 3, "7": 3, "14": 3}
    assert all_["source"] == {"dice": 2, "himalayas": 1, "portals": 1}
    assert all_["company"][0] == ["Acme", 2] and all_["pay"] == 2 and all_["us"] == 3
    assert titles(store.search(Filters(level=["lead"], source=["portals"]), today=TODAY)) == [
        "Lead Backend Engineer"
    ]
    assert titles(store.search(Filters(days=3, us=True, location="tx"), today=TODAY)) == [
        "Lead Backend Engineer"
    ]
    assert store.search(Filters(hide_companies=["acme", "gamma"]), today=TODAY)["total"] == 1
    assert store.search(Filters(company="beta"), today=TODAY)["total"] == 1


def test_sort_and_pages(store: Any) -> None:
    sample(store)
    by_match = titles(store.search(Filters(sort="match"), today=TODAY))
    assert by_match[0] == "Senior Python Developer" and by_match[-1] == "Junior Data Analyst"
    by_pay = titles(store.search(Filters(sort="pay"), today=TODAY))
    assert by_pay[:2] == ["Senior Python Developer", "Java Developer"]  # $145,600 > $120,000
    newest = titles(store.search(Filters(), today=TODAY))
    assert newest[-1] == "Java Developer"  # posted Nov 20
    page = store.search(Filters(), offset=2, limit=2, today=TODAY)
    assert page["total"] == 4 and titles(page) == newest[2:]


def test_hide_board_and_flags(store: Any) -> None:
    sample(store)
    board = {"https://jobs.example.com/1": 7}
    got = store.search(Filters(), on_board=board, today=TODAY)
    assert {r["title"]: r["job_id"] for r in got["items"]}["Senior Python Developer"] == 7
    hidden = store.search(Filters(hide_board=True), on_board=board, today=TODAY)
    assert hidden["total"] == 3 and got["facets"]["hide_board"] == 3


def test_resume_changes_rescore(store: Any) -> None:
    sample(store)
    assert store.use_resume(RESUME) is True
    java = {"skills": [{"category": "x", "items": ["Java", "Spring Boot"]}], "headline": "Java"}
    store.use_resume(java)
    first = titles(store.search(Filters(sort="match"), today=TODAY))[0]
    assert first == "Java Developer"
    assert store.use_resume(None) is False
    assert all(r["match"] is None for r in store.search(Filters(), today=TODAY)["items"])


def test_older_files_are_brought_up_to_date(tmp_path: Path) -> None:
    path = tmp_path / "explore.db"
    with sqlite3.connect(path) as c:  # a file from before search (no new columns, no index)
        c.executescript(explore.SCHEMA.split("CREATE TABLE IF NOT EXISTS refreshes")[0])
        c.execute(
            "INSERT INTO listings (url, dedupe_key, source, title, location, description, "
            "found, seen) VALUES ('https://x.io/1', 'k', 'dice', 'Python Dev', 'Remote', "
            "'Django', '2026-12-01', '2026-12-01')"
        )
    store = explore.ListingStore(path)
    [row] = store.search(Filters(q="django"), today=TODAY)["items"]
    assert row["workplace"] == "remote"
    store.close()


def test_fts_query_is_safe() -> None:
    assert explore._fts_query('C# "or" .NET*') == '"c#"* AND "or"* AND ".net"*'
    assert explore._fts_query("  ") == ""


def test_twenty_thousand_listings_are_fast(store: Any) -> None:
    rng = random.Random(7)
    words = [
        "python",
        "django",
        "java",
        "react",
        "aws",
        "kubernetes",
        "sql",
        "golang",
        "rust",
        "node",
        "docker",
    ]
    places = ["Remote", "Dallas, Texas", "Austin, TX", "Hybrid in Denver, CO", "Berlin"]
    kinds = ["Contract", "Full-time", "Contract, Third Party", "C2C", ""]
    store.use_resume(RESUME)
    items = [
        item(
            n,
            title=f"{rng.choice(['Senior', 'Junior', 'Lead', ''])} {rng.choice(words)} dev {n}",
            company=f"Co {n % 700}",
            source=rng.choice(["dice", "himalayas", "portals", "jobicy"]),
            location=rng.choice(places),
            job_type=rng.choice(kinds),
            salary=rng.choice(["", "$70 - $90 hourly", "$120,000"]),
            posted=f"2026-12-0{rng.randint(1, 7)}",
            description=" ".join(rng.choices(words, k=150)),
        )
        for n in range(20_000)
    ]
    store.save(items, today="2026-12-07")
    board = {f"https://jobs.example.com/{n}": n for n in range(300)}
    cases = [
        Filters(),
        Filters(q="python django"),
        Filters(workplace=["remote"], kind=["contract"], us=True, days=3, sort="match"),
        Filters(q="pyth", level=["senior"], pay=True, hide_board=True, sort="pay"),
        Filters(software=True, hide_excluded=True, source=["dice", "portals"], company="co 1"),
    ]
    for f in cases:
        start = time.perf_counter()
        got = store.search(f, on_board=board, offset=50, limit=50, today=TODAY)
        took = time.perf_counter() - start
        assert took < 0.5, (f, took)
        assert len(got["items"]) <= 50 and got["total"] >= len(got["items"])
    assert store.search(Filters(), today=TODAY)["total"] == 20_000


def test_pay_and_level_rules() -> None:
    assert ranking.pay_value("$90-$110 hourly") == 187_200
    assert ranking.pay_value("USD 143,500.00 - 175,400.00 per year") == 143_500
    assert ranking.pay_value("$120k") == 120_000 and ranking.pay_value("DOE") is None
    assert ranking.level("Sr. Python Engineer", "") == "senior"
    assert ranking.level("Python Engineer", "Requires 7+ years") == "senior"
    assert ranking.level("Staff Engineer", "") == "lead"
    assert ranking.kinds("", "Python Developer", "We win DoD contracts. Full-time.") == ["fulltime"]
