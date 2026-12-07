"""Adding many jobs at once: a LinkedIn results page, an alert email."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from conftest import DESCRIPTION
from test_posting import LINKEDIN_HTML, Ask
from test_web import Client, board  # noqa: F401  (fixture)

from jobhunt import config
from jobhunt.app import App
from jobhunt.posting import PostingError, Reader, job_links

GUEST = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/"


def li_page(title: str, kind: str = "Contract", where: str = "United States") -> str:
    return (
        LINKEDIN_HTML.replace("{desc}", DESCRIPTION)
        .replace("Python Backend Engineer (Contract)", title)
        .replace("<span>Contract</span>", f"<span>{kind}</span>")
        .replace(" United States (Remote) ", f" {where} ")
    )


PAGES = {
    GUEST + "4000000001": li_page("Python Developer"),  # remote only per the card
    GUEST + "4000000002": li_page("Python Developer II", kind="Full-time"),
    GUEST + "4000000003": li_page("Junior Python Developer"),
    GUEST + "4000000004": li_page("Python Engineer"),  # the card says hybrid
}


class Web:
    def __init__(self, pages: dict[str, str], blocked: set[str] = frozenset()) -> None:
        self.pages, self.blocked, self.asked = pages, blocked, []

    def __call__(self, url: str) -> str:
        self.asked.append(url)
        if url in self.blocked:
            raise PostingError("the site blocked the request (HTTP 429)")
        if url not in self.pages:
            raise PostingError("the page answered HTTP 404")
        return self.pages[url]


@pytest.fixture
def app(home: Path, master: dict[str, Any]) -> App:
    (home / "resume" / "resume.json").write_text(json.dumps(master))
    cfg = config.load(home)
    cfg.remote_only, cfg.job_type = True, "contract"
    cfg.exclude_title_words = ["junior"]
    return App(cfg, Ask(), say=lambda _: None)


ITEMS = [
    ("https://www.linkedin.com/jobs/view/4000000001/?trk=x", "Acme United States (Remote)"),
    ("https://www.linkedin.com/jobs/view/python-developer-ii-at-acme-4000000002", "(Remote)"),
    ("https://www.linkedin.com/jobs/view/4000000003", "United States (Remote)"),
    ("https://www.linkedin.com/jobs/view/4000000004", "Python Engineer Acme Austin, TX (Hybrid)"),
    ("https://www.linkedin.com/jobs/view/4000000005", ""),  # gone
    ("https://www.linkedin.com/jobs/view/4000000001", "duplicate"),
]  # fmt: skip


def test_rules_apply_before_scoring(app: App) -> None:
    ask = app.ask
    web = Web(PAGES)
    out = app.import_links(ITEMS, Reader(ask, fetch=web), pause=0)
    assert out.total == 5  # the duplicate link counts once
    [job_id] = out.added
    job = app.require(job_id)
    assert job.title == "Python Developer" and job.remote and job.status == "scored"
    assert job.url == "https://www.linkedin.com/jobs/view/4000000001"
    assert out.dropped == {"not contract": 1, "title has 'junior'": 1, "not remote": 1}
    assert len(out.failed) == 1 and "4000000005" in out.failed[0]
    assert sum("Score" in p or "score" in p for p in ask.prompts) <= 1  # only the kept one
    assert "1 new job(s) added" in out.text() and "3 skipped by your rules" in out.text()

    again = app.import_links(ITEMS, Reader(ask, fetch=Web(PAGES)), pause=0)
    assert again.known == 1 and again.added == []  # already on the board: not re-read


def test_stops_when_the_site_says_slow_down(app: App) -> None:
    web = Web(PAGES, blocked={GUEST + "4000000002"})
    out = app.import_links(ITEMS, Reader(app.ask, fetch=web), pause=0)
    assert len(out.added) == 1 and "Stopped after 1 of 5" in out.stopped
    assert GUEST + "4000000003" not in web.asked


def test_job_links_in_an_alert_email() -> None:
    email = """<a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=abc">
      Python Developer</a> <a href="https://www.linkedin.com/comm/jobs/view/4012345678/?x=1">
      View job</a> https://www.linkedin.com/jobs/view/senior-dev-at-acme-4099999999?refId=2
      https://www.dice.com/job-detail/eea902d2-b3af-423f-a723-959a588e7f16"""
    assert job_links(email) == [
        "https://www.linkedin.com/jobs/view/4012345678",
        "https://www.linkedin.com/jobs/view/4099999999",
        "https://www.dice.com/job-detail/eea902d2-b3af-423f-a723-959a588e7f16",
    ]


def test_board_adds_many(board: Any) -> None:  # noqa: F811
    b, c, _ = board
    b.import_pause = 0
    b._reader_factory = lambda ask: Reader(ask, fetch=Web(PAGES))
    b.cfg.remote_only, b.cfg.job_type = True, "contract"
    b.cfg.exclude_title_words = ["junior"]
    links = [{"url": u, "hint": h} for u, h in ITEMS]
    task = c.post("/api/add", {"links": links, "source": "LinkedIn search"})
    assert task["label"] == "Add 6 jobs"  # deduplicated while adding
    b.tasks.wait()
    task = c.get("/api/state")["task"]
    assert task["state"] == "done", task["messages"]
    assert len(task["result"]["added"]) == 1
    assert any("added and scored" in m for m in task["messages"])
    [card] = c.get("/api/state")["jobs"]
    assert c.get(f"/api/jobs/{card['id']}")["search"] == "LinkedIn search"
    c.post("/api/add", {"links": []}, 400)
    c.post("/api/add", {"links": ["not a link"]}, 400)
