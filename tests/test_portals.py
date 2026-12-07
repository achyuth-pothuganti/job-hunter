"""Company career-page readers, with recorded (trimmed) answers from each hiring system."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from jobhunt import config, discover, explore, sources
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
    # Details only for remote/contract-looking postings, never for the rest.
    detail_urls = [u for u, d in web.calls if d is None]
    assert len(detail_urls) == 2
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
    board = explore._finish(
        explore.Listing(url="https://www.dice.com/job-detail/1", source="dice",
                        title="Python Developer", company="Acme", description="short")
    )  # fmt: skip
    own = explore._finish(
        explore.Listing(url="https://boards.greenhouse.io/acme/jobs/7", source="portals",
                        title="Python Developer", company="Acme", description="the full text")
    )  # fmt: skip
    assert store.save([board]) == (1, 0)
    assert store.save([own]) == (0, 1)
    [row] = store.rows()
    assert row["url"] == "https://boards.greenhouse.io/acme/jobs/7" and row["source"] == "portals"
    assert store.get(row["id"]).description == "the full text"
    store.close()
