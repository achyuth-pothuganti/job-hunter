"""Dice and company career portals, with fake web pages."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import DESCRIPTION
from test_posting import DICE_HTML, POSTING

from jobhunt import config, sources
from jobhunt.posting import PostingError
from jobhunt.search import find_jobs

TODAY = datetime.now(UTC).date().isoformat()
OLD = (datetime.now(UTC) - timedelta(days=60)).date().isoformat()
LINK_A = "https://www.dice.com/job-detail/11111111-1111-1111-1111-111111111111"
LINK_B = "https://www.dice.com/job-detail/22222222-2222-2222-2222-222222222222"


def cfg_for(home: Path, **values: Any) -> config.Config:
    cfg = config.load(home)
    cfg.search_terms, cfg.sites = ["python developer"], []
    cfg.remote_only, cfg.job_type, cfg.hours_old = True, "contract", 168
    cfg.exclude_title_words = ["intern"]
    for k, v in values.items():
        setattr(cfg, k, v)
    return cfg


class Web:
    """url -> body; records what was asked for."""

    def __init__(self, pages: dict[str, str]) -> None:
        self.pages, self.asked = pages, []

    def __call__(self, url: str) -> str:
        self.asked.append(url)
        for prefix, body in self.pages.items():
            if url.startswith(prefix):
                return body
        raise PostingError("the page answered HTTP 404")


def dice_web() -> Web:
    onsite = dict(POSTING, title="Python Developer (Onsite)", jobLocationType="")
    return Web(
        {
            "https://www.dice.com/jobs?": f'<a href="{LINK_A}">a</a> <a href="{LINK_B}">b</a> '
            f'<a href="{LINK_A}">again</a>',
            LINK_A: DICE_HTML.replace("{json}", json.dumps(POSTING)),
            LINK_B: DICE_HTML.replace("{json}", json.dumps(onsite)),
        }
    )


def test_dice_search_url_uses_dice_filters(home: Path) -> None:
    url = sources.dice_search_url("python developer", cfg_for(home))
    assert "q=python+developer" in url and "workplaceTypes=Remote" in url
    assert "employmentType=CONTRACTS" in url and "postedDate=SEVEN" in url
    loose = sources.dice_search_url("x", cfg_for(home, remote_only=False, job_type="",
                                                 hours_old=999))  # fmt: skip
    assert "workplaceTypes" not in loose and "employmentType" not in loose
    assert "postedDate" not in loose


def test_dice_in_find_jobs(home: Path) -> None:
    web = dice_web()
    report = find_jobs(cfg_for(home, sites=["dice"]), fetch=web)
    assert report.found == 2 and report.dropped == {"not remote": 1}
    [job] = report.kept
    assert job.company == "EmployVision" and job.site == "dice.com"
    assert job.search == "python developer / Dice" and job.job_type == "contract"
    assert web.asked.count(LINK_A) == 1  # duplicates on the search page are read once


def test_dice_skips_jobs_you_already_have(home: Path) -> None:
    web = dice_web()
    report = find_jobs(cfg_for(home, sites=["dice"]), fetch=web, known=lambda u: u == LINK_A)
    assert LINK_A not in web.asked and report.found == 1


def test_dice_blocked_is_reported_not_fatal(home: Path) -> None:
    report = find_jobs(cfg_for(home, sites=["dice"]), fetch=Web({}))
    assert report.found == 0 and "python developer / Dice" in report.errors[0]


# --- career portals --------------------------------------------------------------------

LONG = DESCRIPTION + " Python, FastAPI. "


def gh_job(n: int, title: str, location: str, content: str, posted: str = TODAY) -> dict:
    return {
        "absolute_url": f"https://job-boards.greenhouse.io/acme/jobs/{n}",
        "title": title,
        "location": {"name": location},
        "content": content.replace("<", "&lt;").replace(">", "&gt;"),
        "first_published": f"{posted}T10:00:00-05:00",
        "metadata": [],
        "company_name": "Acme",
    }


def portal_web() -> Web:
    gh_jobs = [
        gh_job(1, "Senior Python Engineer", "Remote, United States",
               f"<p>{LONG} This is a 6-month contract role.</p>"),
        gh_job(2, "Python Engineer", "Remote, United States", f"<p>{LONG}</p>"),  # full-time
        gh_job(3, "Account Executive", "Remote", "<p>Sell things. contract role</p>"),  # topic
        gh_job(4, "Python Contractor", "Remote", f"<p>{LONG}</p>", posted=OLD),  # too old
    ]  # fmt: skip
    lever_jobs = [
        {
            "text": "Backend Developer (Python)",
            "hostedUrl": "https://jobs.lever.co/beta/abc",
            "categories": {"commitment": "Contract", "location": "US"},
            "workplaceType": "remote",
            "descriptionPlain": LONG,
            "lists": [{"text": "You have", "content": "<li>Django</li>"}],
            "createdAt": datetime.now(UTC).timestamp() * 1000,
        },
        {
            "text": "Python Developer",
            "hostedUrl": "https://jobs.lever.co/beta/def",
            "categories": {"commitment": "Contract", "location": "Austin"},
            "workplaceType": "hybrid",
            "descriptionPlain": LONG,
            "createdAt": datetime.now(UTC).timestamp() * 1000,
        },
    ]
    ashby_jobs = {
        "jobs": [
            {
                "title": "Python Engineer",
                "jobUrl": "https://jobs.ashbyhq.com/gamma/1",
                "employmentType": "Contract",
                "workplaceType": "Remote",
                "isRemote": True,
                "location": "United States",
                "descriptionPlain": LONG,
                "publishedAt": f"{TODAY}T00:00:00Z",
                "compensation": {"compensationTierSummary": "$80 - $95 / hr"},
            },
            {
                "title": "Python Engineer (Hidden)",
                "jobUrl": "https://jobs.ashbyhq.com/gamma/2",
                "isListed": False,
                "descriptionPlain": LONG,
            },
        ]
    }
    return Web(
        {
            "https://boards-api.greenhouse.io/v1/boards/acme/jobs": json.dumps({"jobs": gh_jobs}),
            "https://boards-api.greenhouse.io/v1/boards/acme": json.dumps({"name": "Acme Inc"}),
            "https://api.lever.co/v0/postings/beta": json.dumps(lever_jobs),
            "https://api.ashbyhq.com/posting-api/job-board/gamma": json.dumps(ashby_jobs),
        }
    )


def test_career_portals(home: Path) -> None:
    cfg = cfg_for(home, companies=["greenhouse:acme", "lever:beta", "ashby:gamma"])
    report = find_jobs(cfg, fetch=portal_web())
    assert report.errors == []
    kept = {j.url: j for j in report.kept}
    assert set(kept) == {
        "https://job-boards.greenhouse.io/acme/jobs/1",
        "https://jobs.lever.co/beta/abc",
        "https://jobs.ashbyhq.com/gamma/1",
    }
    assert report.dropped == {"not contract": 1, "not remote": 1}
    gh = kept["https://job-boards.greenhouse.io/acme/jobs/1"]
    assert gh.company == "Acme" and gh.search == "acme careers (greenhouse)"
    assert "6-month contract" in gh.description and "<p>" not in gh.description
    assert "Django" in kept["https://jobs.lever.co/beta/abc"].description
    assert kept["https://jobs.ashbyhq.com/gamma/1"].salary == "$80 - $95 / hr"


def test_portal_errors_and_topics(home: Path) -> None:
    cfg = cfg_for(home, companies=["greenhouse:nope"])
    report = find_jobs(cfg, fetch=portal_web())
    assert "nope careers (greenhouse)" in report.errors[0]
    assert sources.topic_words(cfg_for(home, search_terms=["Senior Python Developer",
                                                           "django developer"])) == [
        "python", "django"]  # fmt: skip
    assert sources.topic_words(cfg_for(home, company_keywords=["FastAPI"])) == ["fastapi"]


def test_companies_setting_is_checked(home: Path) -> None:
    path = home / "config.yaml"
    path.write_text(path.read_text() + "\ncompanies: [Greenhouse:GitLab, lever:acme]\n")
    assert config.load(home).companies == ["greenhouse:gitlab", "lever:acme"]
    path.write_text(path.read_text().replace("lever:acme", "workday:acme"))
    with pytest.raises(config.ConfigError, match="greenhouse:gitlab"):
        config.load(home)
