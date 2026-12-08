"""Widen my search: matching a title to an O*NET occupation, related occupations and their
titles, counted in Explore. Small made-up files in O*NET's real layouts; no network."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_web import board  # noqa: F401  (fixture)

from jobhunt import explore, widen
from jobhunt.explore import Filters, Listing

OCCUPATIONS = """O*NET-SOC Code,Title,Description
15-1252.00,Software Developers,Write software.
15-1253.00,Software Quality Assurance Analysts and Testers,Test software.
15-1255.00,Web and Digital Interface Designers,Design websites.
15-2051.00,Data Scientists,Analyze data.
15-1243.00,Database Architects,Design databases.
17-2141.00,Mechanical Engineers,Design machines.
17-2051.00,Civil Engineers,Design roads.
17-2071.00,Electrical Engineers,Design circuits.
17-2011.00,Aerospace Engineers,Design aircraft.
51-9151.00,Photographic Process Workers and Processing Machine Operators,Develop film.
"""
RELATED = """O*NET-SOC Code,Title,Related O*NET-SOC Code,Related Title,Relatedness Tier,Index
15-1252.00,Software Developers,15-1253.00,Software Quality Assurance Analysts and Testers,Primary-Short,1
15-1252.00,Software Developers,15-2051.00,Data Scientists,Primary-Short,2
15-1252.00,Software Developers,15-1243.00,Database Architects,Primary-Long,6
15-1252.00,Software Developers,17-2141.00,Mechanical Engineers,Supplemental,12
"""  # noqa: E501
REPORTED = """O*NET-SOC Code,Title,Reported Job Title,Shown in My Next Move
15-1252.00,Software Developers,Software Engineer,Y
15-1252.00,Software Developers,Developer,N
15-1253.00,Software Quality Assurance Analysts and Testers,QA Analyst (Quality Assurance Analyst),N
15-1253.00,Software Quality Assurance Analysts and Testers,Software Test Engineer,Y
15-2051.00,Data Scientists,Data Scientist,Y
15-1243.00,Database Architects,Database Developer,Y
17-2141.00,Mechanical Engineers,Engineer,N
17-2141.00,Mechanical Engineers,Design Engineer,Y
"""
JOB_TITLES = """O*NET-SOC Code,Title,Job Title,Short Title,Source(s)
15-1252.00,Software Developers,Developer,,08
15-1253.00,Software Quality Assurance Analysts and Testers,User Experience Designer (UX Designer),UX Designer,08
15-1255.00,Web and Digital Interface Designers,UX Designer (User Experience Designer),UX Designer,08
51-9151.00,Photographic Process Workers and Processing Machine Operators,Developer,,"08,10"
17-2051.00,Civil Engineers,Engineer,,10
17-2071.00,Electrical Engineers,Engineer,,10
17-2011.00,Aerospace Engineers,Engineer,,10
"""  # noqa: E501
FILES = {
    "occupation_data.csv": OCCUPATIONS,
    "related_occupations.csv": RELATED,
    "sample_of_reported_titles.csv": REPORTED,
    "job_titles.csv": "﻿" + JOB_TITLES,
}


def fake_fetch(asked: list[str]) -> Any:
    def fetch(url: str) -> str:
        asked.append(url)
        return FILES[url.rsplit("/", 1)[1]]

    return fetch


@pytest.fixture
def onet() -> widen.Onet:
    return widen.Onet.from_texts(FILES)


def test_titles_find_their_occupation(onet: widen.Onet) -> None:
    # Words O*NET never uses (python) are left out; Software Developers' own name has
    # "developer", so it wins over the film developers who report the title more often.
    assert onet.candidates("Senior Python Developer") == ["15-1252.00", "51-9151.00"]
    assert onet.occupation("Software Engineer II") == "15-1252.00"
    # The same title in two occupations: the one named for it ("Designers").
    assert onet.occupation("UX Designer") == "15-1255.00"
    assert onet.occupation("QA Analyst") == "15-1253.00"  # the part in brackets is dropped
    assert onet.occupation("Data Scientist, ML") == "15-2051.00"  # closest by words
    assert onet.occupation("Barista") == "" and onet.occupation("") == ""
    assert onet.vague("engineer") and not onet.vague("developer")


def test_a_lone_generic_word_is_no_match(onet: widen.Onet, monkeypatch: Any) -> None:
    assert onet.occupation("Python Engineer") != ""
    monkeypatch.setattr(widen, "VAGUE", 3)  # "engineer": 4 occupations here, 40 in O*NET
    assert onet.occupation("Python Engineer") == ""


def listings(tmp_path: Path, *titles: str) -> explore.ListingStore:
    s = explore.ListingStore(tmp_path / "explore.db")
    s.save([explore._finish(Listing(url=f"https://x.io/{n}", source="dice", title=t,
                                    company="Acme")) for n, t in enumerate(titles)])  # fmt: skip
    return s


def test_suggestions_with_counts(onet: widen.Onet, tmp_path: Path) -> None:
    s = listings(
        tmp_path, "Senior Software Test Engineer", "QA Analyst II", "Data Scientists",
        "Lead Data Scientist", "Design Engineer", "Engineer", "Software Engineer",
    )  # fmt: skip
    got = widen.suggest(onet, "Python Developer", ["software test engineer"], s)
    assert got["occupation"] == {"code": "15-1252.00", "title": "Software Developers"}
    assert got["others"] == [{"code": "51-9151.00", "title": onet.names["51-9151.00"]}]
    assert "CC BY 4.0" in got["credit"]
    qa, data, db, mech = got["related"]
    assert (qa["close"], db["close"], mech["close"]) == (True, False, False)
    # Software Test Engineer is already searched: left out. Most listings first.
    assert [(t["title"], t["count"]) for t in qa["titles"]] == [
        ("QA Analyst", 1), ("Software Quality Assurance Analysts and Testers", 0),
    ]  # fmt: skip
    assert qa["count"] == 1
    assert data["titles"][0] == {"title": "Data Scientist", "count": 2} and data["count"] == 2
    assert db["count"] == 0
    # "Engineer" alone is in several occupations: not suggested.
    assert [t["title"] for t in mech["titles"]] == ["Design Engineer", "Mechanical Engineers"]
    assert mech["count"] == 1
    # Another occupation picked by hand; one that doesn't exist.
    assert widen.suggest(onet, "Developer", [], s, "51-9151.00")["related"] == []
    with pytest.raises(KeyError):
        widen.suggest(onet, "Developer", [], s, "99-9999.00")
    assert widen.suggest(onet, "Barista", [], s)["occupation"] is None
    s.close()


def test_explore_title_search(tmp_path: Path) -> None:
    s = listings(tmp_path, "Data Scientists", "Data Engineer", "Scientist of Data")
    titles = lambda q: sorted(r["title"] for r in s.search(Filters(q=q))["items"])  # noqa: E731
    assert titles('title:"Data Scientist"') == ["Data Scientists"]
    assert titles('title:"data" engineer') == ["Data Engineer"]
    assert len(titles('title:"data')) == 3  # not closed yet: still a title search
    assert s.title_counts(["Data Scientist", ""]) == {"Data Scientist": 1, "": 0}
    assert s.title_count_any(["Data Scientist", "Data Engineer"]) == 2
    s.close()


def test_download(tmp_path: Path) -> None:
    asked: list[str] = []
    assert not widen.ready(tmp_path)
    widen.download(tmp_path, fake_fetch(asked))
    assert widen.ready(tmp_path) and len(asked) == 4
    assert all(u.startswith(widen.BASE) for u in asked)
    assert widen.load(tmp_path).occupation("Software Engineer") == "15-1252.00"
    widen.download(tmp_path, fake_fetch(asked))
    assert len(asked) == 4  # once
    (widen.folder(tmp_path) / "job_titles.csv").unlink()
    with pytest.raises(ValueError, match="didn't look right"):
        widen.download(tmp_path, lambda _u: "<html>Maintenance</html>")
    assert not widen.ready(tmp_path)


def test_board(board: Any) -> None:  # noqa: F811
    b, c, _ = board
    st = c.get("/api/widen")
    assert st["ready"] is False and st["terms"] == ["backend"]
    c.post("/api/widen", {"term": "Developer"}, 409)
    asked: list[str] = []
    b._fetch = fake_fetch(asked)
    c.post("/api/widen/download", {})
    b.tasks.wait()
    assert c.get("/api/state")["task"]["state"] == "done" and c.get("/api/widen")["ready"]
    c.post("/api/widen", {"term": " "}, 400)
    c.post("/api/widen", {"term": "Developer", "code": "99-9999.00"}, 404)
    test_job = Listing(url="https://x.io/1", source="dice", title="Software Test Engineer",
                       company="A")  # fmt: skip
    b.listings.save([explore._finish(test_job)])
    got = c.post("/api/widen", {"term": "Software Engineer"})
    assert got["related"][0]["titles"][0] == {"title": "Software Test Engineer", "count": 1}
    assert c.post("/api/widen/add", {"title": "Software Test Engineer"})["terms"] == [
        "backend", "Software Test Engineer",
    ]  # fmt: skip
    assert "Software Test Engineer" in (b.cfg.root / "config.yaml").read_text()
    assert len(c.post("/api/widen/add", {"title": "software test engineer"})["terms"]) == 2
    c.post("/api/widen/add", {"title": ""}, 400)
