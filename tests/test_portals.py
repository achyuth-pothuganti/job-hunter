"""Company career-page readers, with recorded (trimmed) answers from each hiring system."""

from __future__ import annotations

import gzip
import itertools
import json
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml
from test_web import board  # noqa: F401  (fixture)

from jobhunt import config, crawl, discover, explore, sources
from jobhunt.posting import PostingError

GUID = "f3120bf4-745e-43d4-a550-ff499bafe46e"
PAYLOCITY_PAGE = """<html><script>
window.pageData = {"ModuleTitle": "Mile Two, LLC", "Jobs": [
 {"JobId": 4702877, "JobTitle": "Site Reliability Engineer", "LocationName": "Remote Worker - N/A",
  "PublishedDate": "2026-12-01T16:44:24-06:00", "Description": "", "IsInternal": false,
  "JobLocation": {"City": "DAYTON", "State": "OH", "Country": "USA"}, "IsRemote": true},
 {"JobId": 4702878, "JobTitle": "Contract Data Engineer", "LocationName": "Dayton, OH (Hybrid)",
  "PublishedDate": "2026-11-20T09:00:00-06:00", "Description": "<p>Spark</p>",
  "IsInternal": false, "JobLocation": {"City": "DAYTON", "State": "OH"}, "IsRemote": false},
 {"JobId": 4702879, "JobTitle": "Internal Transfer", "IsInternal": true, "IsRemote": true}
]};
</script></html>"""

CATS_LIST = """<html><head><title>Careers | DevSelect</title></head><body>
<a class="table-row" href="/careers/25605/jobs/15975275-Senior-React-Native-Developer"
   data-discover="true"><div class="data-cell title-cell">Senior React Native Developer</div>
   <div class="data-cell" data-label="Location">United States</div></a>
<a class="table-row" href="/careers/25605/jobs/10831486-NET-Developer" data-discover="true">
   <div class="data-cell title-cell">.NET Developer</div>
   <div class="data-cell" data-label="Location">Redmond, WA</div></a>
<a class="table-row" href="/careers/99999/jobs/1-Elsewhere"><div class="title-cell">X</div></a>
</body></html>"""
CATS_JOB = """<html><head>
<meta name="description" property="og:description" content="Title: Senior React Native Developer
Location: Remote
Openings: 2
Type: Contract

The Client is looking for a Senior React Native Developer."/>
</head><body><div class="job-description"><b>Title: Senior React Native Developer</b><br/>
<p>Build Progressive Web Applications with React Native and TypeScript.</p></div>
<script>window.__data = "\\"datePosted\\",[\\"D\\",1764979200000],\\"formBundle\\""</script>
</body></html>"""

WD = "https://nvidia.wd5.myworkdayjobs.com"
WD_API = f"{WD}/wday/cxs/nvidia/externalsite"


def wd_page(offset: int) -> dict[str, Any]:
    if offset == 0:
        rows = [
            {"title": "Senior Python Engineer", "externalPath": "/job/US-Remote/Senior-Python_JR1",
             "locationsText": "US, Remote", "postedOn": "Posted 3 Days Ago"},
            {"title": "Contract Data Analyst", "externalPath": "/job/US-CA/Analyst_JR2",
             "locationsText": "US, CA, Santa Clara", "postedOn": "Posted Today"},
        ] + [
            {"title": f"Engineer {n}", "externalPath": f"/job/US-CA/Engineer_{n}",
             "locationsText": "US, CA, Santa Clara", "postedOn": "Posted 30+ Days Ago"}
            for n in range(18)
        ]  # fmt: skip
        return {"total": 23, "jobPostings": rows}
    rows = [
        {"title": f"Later {n}", "externalPath": f"/job/US-TX/Later_{n}",
         "locationsText": "US, TX, Austin", "postedOn": "Posted Yesterday"}
        for n in range(3)
    ]  # fmt: skip
    return {"total": 0, "jobPostings": rows}  # Workday says the total on page one only


WD_DETAIL = {
    "jobPostingInfo": {
        "jobDescription": "<p>Python and Django services.</p>",
        "location": "US, Remote",
        "timeType": "Full time",
        "startDate": "2026-12-04",
    }
}


class Boards:
    """Fake hiring systems; records every request (and POST body)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.workday_html = False

    def __call__(self, url: str, data: Any = None) -> str:
        self.calls.append((url, data))
        if url == f"https://recruiting.paylocity.com/recruiting/jobs/All/{GUID}":
            return PAYLOCITY_PAGE
        if url == "https://devselect.catsone.com/careers/25605/jobs":
            return CATS_LIST
        if url.startswith("https://devselect.catsone.com/careers/25605/jobs/15975275"):
            return CATS_JOB
        if url.startswith("https://devselect.catsone.com/careers/25605/jobs/"):
            raise PostingError("the page answered HTTP 500")
        if url == f"{WD_API}/jobs":
            if self.workday_html:
                return "<html>Workday sign-in</html>"
            return json.dumps(wd_page(data["offset"]))
        if url == f"{WD_API}/job/US-Remote/Senior-Python_JR1":
            return json.dumps(WD_DETAIL)
        if "workable.com" in url:
            return json.dumps(WORKABLE)
        if "smartrecruiters.com" in url:
            return json.dumps(SMARTRECRUITERS)
        raise PostingError("the page answered HTTP 404")


WORKABLE = {
    "name": "Acme",
    "jobs": [
        {"title": "Python Developer", "shortlink": "https://apply.workable.com/j/ABC",
         "url": "https://apply.workable.com/acme/j/ABC/", "city": "Austin", "state": "TX",
         "country": "United States", "telecommuting": True, "employment_type": "Contract",
         "published_on": "2026-12-02", "description": "<p>Django</p>"},
    ],
}  # fmt: skip
SMARTRECRUITERS = {
    "totalFound": 1,
    "content": [
        {"id": "744", "name": "Backend Engineer", "releasedDate": "2026-12-05T10:00:00Z",
         "company": {"identifier": "BoschGroup", "name": "Bosch Group"},
         "location": {"fullLocation": "Remote, US", "remote": True},
         "typeOfEmployment": {"label": "Full-time"}},
    ],
}  # fmt: skip


def test_paylocity() -> None:
    web = Boards()
    jobs = sources.read_board("paylocity", GUID, web)
    assert [j.title for j in jobs] == ["Site Reliability Engineer", "Contract Data Engineer"]
    sre, data = jobs
    assert sre.company == "Mile Two, LLC" and sre.remote is True and sre.site == "paylocity"
    assert sre.url == f"https://recruiting.paylocity.com/recruiting/jobs/Details/4702877/{GUID}"
    assert sre.location == "Remote Worker - N/A (Dayton, OH)" and sre.date_posted == "2026-12-01"
    assert data.remote is False and data.job_type == "contract" and data.description == "Spark"
    with pytest.raises(PostingError, match="not readable"):
        sources.paylocity(GUID, lambda _u: "<html>no data</html>")


def test_cats_reads_new_job_pages_only() -> None:
    web = Boards()
    react, dotnet = sources.read_board("cats", "devselect/25605", web)
    assert react.company == "DevSelect" and react.site == "cats"
    assert react.url == (
        "https://devselect.catsone.com/careers/25605/jobs/15975275-Senior-React-Native-Developer"
    )
    assert react.location == "Remote" and react.remote is True and react.job_type == "contract"
    assert "Progressive Web Applications" in (react.description or "")
    assert react.date_posted == "2025-12-06"
    assert dotnet.location == "Redmond, WA" and dotnet.description == ""  # its page failed
    # Seen before: no job pages are read again.
    web.calls.clear()
    sources.read_board("cats", "devselect/25605", web, seen=lambda _u: True)
    assert [u for u, _ in web.calls] == ["https://devselect.catsone.com/careers/25605/jobs"]


def test_workday_pages_and_details() -> None:
    web = Boards()
    jobs = sources.read_board("workday", "nvidia/wd5/externalsite", web)
    assert len(jobs) == 23  # paged past the first 20 though page two says total 0
    offsets = [d["offset"] for u, d in web.calls if u.endswith("/jobs")]
    assert offsets == [0, 20]
    py = jobs[0]
    assert py.url == f"{WD}/externalsite/job/US-Remote/Senior-Python_JR1"
    assert py.remote is True and py.description == "Python and Django services."
    assert py.date_posted == "2026-12-04" and py.company == "Nvidia" and py.site == "workday"
    analyst = jobs[1]
    assert analyst.job_type == "contract" and analyst.description == ""  # its page 404s
    # Details for new postings whose title your rules keep (here: all), likely ones first.
    detail_urls = [u for u, d in web.calls if d is None]
    assert len(detail_urls) == 23 and detail_urls[0].endswith("Senior-Python_JR1")
    web.workday_html = True
    with pytest.raises(PostingError, match="Workday site not readable"):
        sources.read_board("workday", "nvidia/wd5/externalsite", web)


def test_workable_and_smartrecruiters() -> None:
    web = Boards()
    [w] = sources.read_board("workable", "acme", web)
    assert w.company == "Acme" and w.remote is True and w.job_type == "contract"
    assert w.location == "Remote (Austin, TX, United States)" and w.description == "Django"
    [s] = sources.read_board("smartrecruiters", "boschgroup", web)
    assert s.url == "https://jobs.smartrecruiters.com/BoschGroup/744"
    assert s.company == "Bosch Group" and s.remote is True and s.date_posted == "2026-12-05"


def test_new_company_ids_in_config(home: Path) -> None:
    path = home / "config.yaml"
    raw = yaml.safe_load(path.read_text())
    raw["companies"] = [f"paylocity:{GUID}", "cats:devselect/25605", "workday:nvidia/wd5/site"]
    path.write_text(yaml.safe_dump(raw))
    assert len(config.load(home).companies) == 3
    raw["companies"] = ["workday:nvidia"]  # needs tenant, wd number and site
    path.write_text(yaml.safe_dump(raw))
    with pytest.raises(config.ConfigError, match="workday"):
        config.load(home)


# --- company ids from links, the company list ------------------------------------------


@pytest.mark.parametrize(
    ("url", "want"),
    [
        ("https://boards.greenhouse.io/acme/jobs/123", ("greenhouse", "acme")),
        ("https://job-boards.greenhouse.io/acme", ("greenhouse", "acme")),
        ("https://boards.greenhouse.io/embed/job_app?for=beta&token=9", ("greenhouse", "beta")),
        ("https://boards-api.greenhouse.io/v1/boards/acme/jobs", ("greenhouse", "acme")),
        ("https://jobs.lever.co/Gamma-Co/abc-123", ("lever", "gamma-co")),
        ("jobs.ashbyhq.com/zeta-labs/9f1c", ("ashby", "zeta-labs")),
        ("https://apply.workable.com/delta/j/ABC12/", ("workable", "delta")),
        ("https://delta.workable.com/", ("workable", "delta")),
        ("https://jobs.smartrecruiters.com/BoschGroup/744000", ("smartrecruiters", "boschgroup")),
        ("https://careers.smartrecruiters.com/Visa", ("smartrecruiters", "visa")),
        (f"https://recruiting.paylocity.com/recruiting/jobs/All/{GUID}", ("paylocity", GUID)),
        (
            f"https://recruiting.paylocity.com/Recruiting/Jobs/Details/4702877/{GUID.upper()}",
            ("paylocity", GUID),
        ),
        ("https://devselect.catsone.com/careers/25605/jobs/1-Dev", ("cats", "devselect/25605")),
        (
            "https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/x_JR1",
            ("workday", "nvidia/wd5/nvidiaexternalcareersite"),
        ),
        ("https://acme.wd1.myworkdayjobs.com/Careers", ("workday", "acme/wd1/careers")),
        ("https://apply.workable.com/j/ABC12", None),  # a short link names no company
        ("https://www.workable.com/", None),
        ("https://acme.wd1.myworkdayjobs.com/", None),  # no site: never guessed
        ("https://acme.wd1.myworkdayjobs.com/robots.txt", None),
        ("https://devselect.catsone.com/", None),
        ("https://example.com/careers", None),
    ],
)
def test_parse_ats_url(url: str, want: tuple[str, str] | None) -> None:
    assert discover.parse_ats_url(url) == want


def test_links_in_text_find_every_system() -> None:
    text = (
        '<a href="https://boards.greenhouse.io/acme/jobs/1">x</a> Apply at '
        f"https://recruiting.paylocity.com/recruiting/jobs/Details/1/{GUID}, or "
        "devselect.catsone.com/careers/25605/jobs/2. &amp; https://x.wd3.myworkdayjobs.com/Ext"
    )
    assert discover.links_in(text) == [
        ("greenhouse", "acme"), ("paylocity", GUID), ("cats", "devselect/25605"),
        ("workday", "x/wd3/ext"),
    ]  # fmt: skip


def test_links_are_verified_and_names_must_match() -> None:
    web = Boards()
    found = discover.find_by_link("paylocity", GUID, web, hint="Mile Two")
    assert found is not None and found.name == "Mile Two, LLC"
    assert discover.find_by_link("paylocity", GUID, web, hint="Someone Else") is None
    assert discover.find_by_link("cats", "devselect/25605", web, hint="DevSelect") is not None
    wd = discover.find_by_link("workday", "nvidia/wd5/externalsite", web, hint="NVIDIA")
    assert wd is not None and wd.name == "Nvidia"
    web.workday_html = True  # a wrong site name answers with a web page
    assert discover.find_by_link("workday", "nvidia/wd5/externalsite", web) is None
    assert discover.find_by_link("cats", "nobody/1", web) is None  # 404


def test_inactive_after_three_failed_runs(tmp_path: Path) -> None:
    store = explore.ListingStore(tmp_path / "explore.db")
    store.watch("greenhouse", "gone", "Gone", "link")
    store.checked("greenhouse", "gone", None)
    store.checked("greenhouse", "gone", None, soft=True)  # a rate limit doesn't count
    store.checked("greenhouse", "gone", None)
    assert [c["misses"] for c in store.companies()] == [2]
    store.checked("greenhouse", "gone", None)
    assert store.companies() == []
    [row] = store.companies(inactive=True)
    assert row["status"] == "inactive" and row["misses"] == 3
    assert store.watch("greenhouse", "gone", "Gone", "link") is False  # not by itself
    assert store.watch("greenhouse", "gone", "Gone", "you") is True  # you can bring it back
    assert store.companies()[0]["misses"] == 0
    store.close()


def test_company_page_beats_a_job_board_copy(tmp_path: Path) -> None:
    store = explore.ListingStore(tmp_path / "explore.db")
    copy = explore._finish(
        explore.Listing(url="https://www.dice.com/job-detail/1", source="dice",
                        title="Python Developer", company="Acme", description="short")
    )  # fmt: skip
    own = explore._finish(
        explore.Listing(url="https://boards.greenhouse.io/acme/jobs/7", source="portals",
                        title="Python Developer", company="Acme", description="the full text")
    )  # fmt: skip
    assert store.save([copy]) == (1, 0)
    assert store.save([own]) == (0, 1)
    [row] = store.rows()
    assert row["url"] == "https://boards.greenhouse.io/acme/jobs/7" and row["source"] == "portals"
    assert store.get(row["id"]).description == "the full text"
    store.close()


# --- Common Crawl seeding, time budget ---------------------------------------------------


class Index:
    """A fake Common Crawl index: 3 pages of Ashby addresses in each crawl, nothing else."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.boards: set[str] = {"acme0", "acme3"}  # the ids whose job list really loads

    def __call__(self, url: str, data: Any = None) -> str:
        self.calls.append(url)
        if url.endswith("/collinfo.json"):
            return json.dumps([{"id": "CC-MAIN-2026-49"}, {"id": "CC-MAIN-2026-45"},
                               {"id": "CC-MAIN-2026-40"}])  # fmt: skip
        if "-index?" in url:
            q = parse_qs(urlsplit(url).query)
            if q["url"] != ["jobs.ashbyhq.com/*"]:
                raise PostingError("the page answered HTTP 404")  # no captures
            if "showNumPages" in q:
                return json.dumps({"pages": 3, "pageSize": 5, "blocks": 15})
            page = int(q["page"][0])
            crawl = url.split("/")[3]
            lines = [
                {"url": f"https://jobs.ashbyhq.com/acme{page * 2 + n}/job-{crawl}"}
                for n in range(2)
            ] + [{"url": "https://jobs.ashbyhq.com/"}]  # no company in it
            return "\n".join(json.dumps(x) for x in lines)
        if url.startswith("https://api.ashbyhq.com/posting-api/job-board/"):
            slug = url.rsplit("/", 1)[1].split("?")[0]
            if slug in self.boards:
                return json.dumps({"jobs": [{"title": "Engineer", "descriptionPlain": "x"}]})
        raise PostingError("the page answered HTTP 404")


def test_seed_pages_through_the_index(tmp_path: Path) -> None:
    store = explore.ListingStore(tmp_path / "explore.db")
    web = Index()
    report = crawl.seed(store, fetch=web, crawls=2, pages=2, check=3)
    assert report.crawls == ["CC-MAIN-2026-49", "CC-MAIN-2026-45"]  # the newest 2
    pages = [u for u in web.calls if "&page=" in u]
    assert len(pages) == 4  # 2 pages (of 3) in each of 2 crawls
    assert report.queued["ashby"] == 4  # acme0..acme3, the same in both crawls
    assert report.checked == 3 and report.waiting == 1  # never more than asked at once
    found = {c["slug"] for c in store.companies()}
    assert found <= {"acme0", "acme3"} and all(c["via"] == "crawl" for c in store.companies())
    again = crawl.seed(store, fetch=web, crawls=1, pages=0, check=10)
    assert again.checked == 1 and again.waiting == 0
    assert {c["slug"] for c in store.companies()} == {"acme0", "acme3"}
    # The misses are remembered: a third run checks nothing again.
    third = crawl.seed(store, fetch=web, crawls=1, pages=2, check=10)
    assert third.queued["ashby"] == 0 and third.checked == 0  # all known already
    assert "Ashby" in report.text()
    assert not crawl.seed_due(store) and crawl.seed_due(store, date.today() + timedelta(days=8))
    store.close()


def test_seed_survives_a_broken_index(tmp_path: Path) -> None:
    store = explore.ListingStore(tmp_path / "explore.db")

    def down(url: str, data: Any = None) -> str:
        raise PostingError("couldn't reach the page (ConnectionError)")

    report = crawl.seed(store, fetch=down, crawls=1, pages=1, check=5)
    assert report.errors and report.checked == 0
    store.close()


class Files:
    """A fake Common Crawl file server: cluster.idx and one cdx file of gzip blocks (3
    addresses a block), for CC-MAIN-2026-45 only; the index server is down."""

    def __init__(self) -> None:
        keys = [f"co,aaa{n:03})/" for n in range(40)] + [f"org,zzz{n:03})/" for n in range(40)]
        rows = [(k, f"https://x.example/{n}") for n, k in enumerate(keys)]
        rows += [(f"com,ashbyhq,jobs)/acme{n}/job", f"https://jobs.ashbyhq.com/acme{n}/job")
                 for n in range(6)]  # fmt: skip
        rows.sort()
        cdx, cluster = b"", []
        for i in range(0, len(rows), 3):
            text = "".join(f"{k} 20261101 {json.dumps({'url': u})}\n" for k, u in rows[i : i + 3])
            block = gzip.compress(text.encode())
            cluster.append(f"{rows[i][0]} 20261101\tcdx-00000.gz\t{len(cdx)}\t{len(block)}\t{i}")
            cdx += block
        base = f"{crawl.DATA}/cc-index/collections/CC-MAIN-2026-45/indexes"
        self.files = {f"{base}/cluster.idx": "\n".join(cluster).encode() + b"\n",
                      f"{base}/cdx-00000.gz": cdx}  # fmt: skip
        self.calls = 0

    def ranges(self, url: str, *, start: int, end: int) -> tuple[bytes, int]:
        self.calls += 1
        if url not in self.files:
            raise PostingError("the page answered HTTP 404")
        data = self.files[url]
        return data[start : end + 1], len(data)

    def fetch(self, url: str, data: Any = None) -> str:
        if url.endswith("/collinfo.json"):
            raise PostingError("couldn't reach the page (ConnectionError)")
        if url.endswith("/crawl-data/index.html"):
            return "<a>CC-MAIN-2026-45</a> <a>CC-MAIN-2026-49</a> <a>CC-MAIN-2026-45</a>"
        if url.startswith("https://api.ashbyhq.com/posting-api/job-board/acme1"):
            return json.dumps({"jobs": [{"title": "Engineer", "descriptionPlain": "x"}]})
        raise PostingError("the page answered HTTP 404")


def test_seed_reads_the_index_files_when_the_server_is_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(crawl, "CHUNK", 200)  # small reads, so the binary search runs
    monkeypatch.setattr(crawl, "FILE_PAUSE", 0.0)
    server = Files()
    blocks = crawl.blocks_for(server.ranges, "CC-MAIN-2026-45", "com,ashbyhq,jobs)/")
    urls = [u for b in blocks for u in crawl.block_urls(server.ranges, "CC-MAIN-2026-45", b,
                                                         "com,ashbyhq,jobs)/")]  # fmt: skip
    assert sorted(urls) == [f"https://jobs.ashbyhq.com/acme{n}/job" for n in range(6)]
    assert len(blocks) <= 4 and server.calls < 40  # not the whole file
    store = explore.ListingStore(tmp_path / "explore.db")
    report = crawl.seed(store, fetch=server.fetch, ranges=server.ranges, crawls=1, pages=1,
                        check=10)  # fmt: skip
    assert report.via == "files" and report.crawls == ["CC-MAIN-2026-45"]  # 49 isn't out yet
    assert report.queued["ashby"] == 6 and report.found["ashby"] == 1
    assert [c["slug"] for c in store.companies()] == ["acme1"]
    assert "Common Crawl files" in report.text()
    store.close()


def test_file_server_slow_down_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    answers: list[Any] = [PostingError("the page answered HTTP 503")] * 2 + [(b"ok", 2)]

    def ranges(url: str, *, start: int, end: int) -> tuple[bytes, int]:
        got = answers.pop(0)
        if isinstance(got, Exception):
            raise got
        return got

    assert crawl.patient(ranges, pause=0)("u", start=0, end=1) == (b"ok", 2)
    missing = crawl.patient(lambda url, **kw: (_ for _ in ()).throw(PostingError("HTTP 404")))
    with pytest.raises(PostingError, match="404"):
        missing("u", start=0, end=1)  # not "slow down": no retry, no wait


def test_spread_picks_blocks_across_the_range() -> None:
    assert crawl.spread(list(range(4)), 5, 0) == [0, 1, 2, 3]
    assert crawl.spread(list(range(100)), 5, 0) == [0, 20, 40, 60, 80]
    assert crawl.spread(list(range(100)), 5, 3) == [3, 23, 43, 63, 83]


def test_time_budget_carries_over(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = config.load(home)
    store = explore.ListingStore(explore.store_path(cfg))
    for n in range(5):
        store.watch("greenhouse", f"co{n}", f"Co {n}", "link")
    clock = [1000.0]
    monkeypatch.setattr(explore.time, "monotonic", lambda: clock[0])
    read: list[str] = []

    def web(url: str, data: Any = None) -> str:
        slug = url.split("/boards/")[1].split("/")[0]
        if "/jobs" in url:
            read.append(slug)
            clock[0] += 40  # each company page takes 40 "seconds"
            return json.dumps({"jobs": []})
        return json.dumps({"name": f"Co {slug[2:]}"})

    entries = explore.watched_boards(cfg, store)
    errors: list[str] = []
    _, left = explore.read_portals(entries, store, web, errors, workers=1, deadline=1100)
    assert read == ["co0", "co1", "co2"] and left == 2  # at 0, 40, 80 s; then out of time
    # Next time the ones not read come first.
    assert explore.watched_boards(cfg, store)[:2] == ["greenhouse:co3", "greenhouse:co4"]
    # A refresh with no time left reads none and says so.
    report = explore.refresh(cfg, store, fetch=web, sources=["portals"], budget=0)
    assert report.portals_left == 5 and "left for the next refresh" in report.text()
    store.close()


def test_companies_cli(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from jobhunt import cli

    cfg = config.load(home)
    store = explore.ListingStore(explore.store_path(cfg))
    store.watch("cats", "devselect/25605", "DevSelect", "link")
    store.close()
    assert cli.main(["companies", "list"]) == 0
    assert "cats:devselect/25605" in capsys.readouterr().out
    assert cli.main(["companies", "remove", "https://devselect.catsone.com/careers/25605"]) == 0
    assert "Removed cats:devselect/25605" in capsys.readouterr().out
    assert cli.main(["companies", "remove", "lever:nobody"]) != 0


def test_import_a_downloaded_list(tmp_path: Path) -> None:
    folder = tmp_path / "employers"
    (folder / "boards" / "ashby").mkdir(parents=True)
    rows = [
        {"ats": "ashby", "board": "acme0", "careers_url": "https://jobs.ashbyhq.com/acme0",
         "name": "Acme 0"},
        {"ats": "ashby", "board": "acme1", "careers_url": "https://jobs.ashbyhq.com/acme1",
         "name": "Acme 1"},
        {"ats": "ashby", "board": "acme3", "careers_url": "https://jobs.ashbyhq.com/acme3",
         "name": "Acme 3", "retired": True, "retired_reason": "gone"},
        {"ats": "personio", "board": "x", "careers_url": "https://x.jobs.personio.de",
         "name": "X"},
        {"ats": "workday", "board": "nadara/wd3/External",
         "careers_url": "https://nadara.wd3.myworkdayjobs.com/External", "name": "Nadara"},
    ]  # fmt: skip
    (folder / "boards" / "ashby" / "a.ndjson").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n"
    )
    (folder / "mine.yml").write_text("tracked:\n  - careers_url: https://jobs.ashbyhq.com/acme0\n")
    (folder / "picture.png").write_bytes(b"\x89PNG https://jobs.lever.co/nope")  # not read
    store = explore.ListingStore(tmp_path / "explore.db")
    report = crawl.import_list(store, folder, fetch=Index(), check=10)
    assert report.files == 2 and report.addresses == 5 and report.other_links == 1
    assert report.queued == {"ashby": 2, "workday": 1}  # the retired row is skipped
    assert report.checked == 3 and report.found == {"ashby": 1}
    [company] = store.companies()
    assert company["slug"] == "acme0" and company["via"] == "list"
    assert "2 file(s)" in report.text()
    again = crawl.import_list(store, folder / "mine.yml", fetch=Index())
    assert sum(again.queued.values()) == 0 and again.checked == 0
    with pytest.raises(ValueError, match="No such file"):
        crawl.import_list(store, tmp_path / "missing.ndjson")
    store.close()


def test_import_from_the_command_line(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from jobhunt import cli

    links = home / "links.txt"
    links.write_text("https://acme.wd1.myworkdayjobs.com/Careers/job/x_1\n")
    assert cli.main(["companies", "import", str(links), "--check", "0"]) == 0
    out = capsys.readouterr().out
    assert "1 file(s): 1 links" in out and "Workday 1" in out and "checked 0" in out


def test_board_companies_api(board: Any) -> None:  # noqa: F811
    b, c, _ = board
    b._fetch = Index()
    c.post("/api/companies/seed", {"crawls": 1, "pages": 3, "check": 10})
    b.tasks.wait()
    assert b.tasks.current.state == "done", b.tasks.current.messages
    assert "Common Crawl" in b.tasks.current.messages[-1]
    state = c.get("/api/companies")
    slugs = {x["slug"]: x for x in state["companies"]}
    assert set(slugs) == {"acme0", "acme3"} and state["active"] == 2 and state["last_seed"]
    assert slugs["acme0"]["portal_name"] == "Ashby" and slugs["acme0"]["via"] == "crawl"
    status, left, _ = c.call("DELETE", "/api/companies", {"portal": "ashby", "slug": "acme0"})
    assert status == 200 and [x["slug"] for x in left["companies"]] == ["acme3"]


def test_verify_the_whole_queue(tmp_path: Path) -> None:
    store = explore.ListingStore(tmp_path / "explore.db")
    store.queue_seeds([("ashby", f"co{n}") for n in range(7)])
    calls: list[str] = []

    def fetch(url: str, **_: Any) -> str:
        calls.append(url)
        slug = url.rsplit("/", 1)[1].split("?")[0]
        if slug == "co5":
            raise PostingError("the page answered HTTP 503")  # not clear: kept for later
        if slug in ("co1", "co4"):
            return json.dumps({"jobs": [{"title": "Engineer", "descriptionPlain": "x"}]})
        raise PostingError("the page answered HTTP 404")

    lines: list[str] = []
    report = crawl.SeedReport()
    crawl.verify_queue(store, lambda: fetch, report, batch=3, say=lines.append)
    assert report.checked == 6 and report.unsure == 1 and report.found["ashby"] == 2
    assert {c["slug"] for c in store.companies()} == {"co1", "co4"}
    assert sum("/co5" in u for u in calls) == 1  # asked once in the run, not over and over
    assert store.pending_seeds(10) == [("ashby", "co5")]  # still queued for a later run
    assert len(lines) == 3 and "2 companies added" in lines[-1]
    assert report.text().startswith("The queue; checked 6, added 2")
    limited = crawl.SeedReport()
    crawl.verify_queue(store, lambda: fetch, limited, limit=0)
    assert limited.checked == 0
    store.close()


def test_queue_waits_when_a_site_says_slow_down(tmp_path: Path) -> None:
    store = explore.ListingStore(tmp_path / "explore.db")
    store.queue_seeds([("ashby", f"co{n}") for n in range(4)])
    refusals = {"left": 8}  # the site refuses two whole batches of four

    def fetch(url: str, **_: Any) -> str:
        if refusals["left"]:
            refusals["left"] -= 1
            raise PostingError("the page answered HTTP 429")
        return json.dumps({"jobs": [{"title": "Engineer", "descriptionPlain": "x"}]})

    waits: list[float] = []
    report = crawl.SeedReport()
    crawl.verify_queue(store, lambda: fetch, report, batch=4, sleep=waits.append)
    assert waits == [crawl.COOL_DOWN] * 2  # two refused batches, then all four answer
    assert report.checked == 4 and report.unsure == 0 and report.found["ashby"] == 4

    store.queue_seeds([("ashby", "late")])
    refusals["left"] = 10**6  # never answers: gives up after COOL_DOWNS waits
    waits.clear()
    stuck = crawl.SeedReport()
    lines: list[str] = []
    crawl.verify_queue(store, lambda: fetch, stuck, sleep=waits.append, say=lines.append)
    assert len(waits) == crawl.COOL_DOWNS and "stopping" in lines[-1]
    assert store.pending_seeds(5) == [("ashby", "late")]
    store.close()


def test_workable_requests_are_spaced(monkeypatch: Any) -> None:
    monkeypatch.setattr(discover, "MIN_GAP", {"workable.com": 0.05})
    times: list[float] = []

    def fetch(url: str, **_: Any) -> str:
        times.append(time.monotonic())
        return "{}"

    get = discover.polite(fetch)
    for n in range(3):
        get(f"https://apply.workable.com/api/v1/widget/accounts/co{n}")
    assert all(b - a >= 0.045 for a, b in itertools.pairwise(times))
