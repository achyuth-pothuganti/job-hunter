from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from jobhunt import config

MASTER: dict[str, Any] = {
    "name": "Sam Rivera",
    "headline": "Software Engineer",
    "email": "sam@example.com",
    "phone": "555-010-0199",
    "location": "Austin, TX",
    "links": ["github.com/samr"],
    "summary": "Engineer with 2 years building web apps in Python and React.",
    "experience": [
        {
            "title": "Software Engineer",
            "org": "Acme",
            "location": "Austin, TX",
            "dates": "Jan 2023 - Present",
            "bullets": [
                "Built REST APIs in Python and Flask serving 40 internal teams",
                "Cut page load time by 35% by moving rendering to React",
                "Wrote SQL reports in PostgreSQL",
            ],
        },
        {
            "title": "Intern",
            "org": "Beta Corp",
            "location": "Remote",
            "dates": "Summer 2022",
            "bullets": ["Fixed bugs in a Django admin"],
        },
    ],
    "projects": [
        {
            "title": "Chess bot",
            "org": "",
            "location": "",
            "dates": "2022",
            "bullets": ["Minimax engine in Python"],
        },
        {
            "title": "Weather app",
            "org": "",
            "location": "",
            "dates": "2021",
            "bullets": ["React app using a public API"],
        },
    ],
    "education": [
        {
            "title": "BS Computer Science",
            "org": "UT Austin",
            "location": "",
            "dates": "2022",
            "bullets": [],
        },
    ],
    "skills": [
        {"category": "Languages", "items": ["Python", "JavaScript", "SQL"]},
        {"category": "Tools", "items": ["React", "Flask", "PostgreSQL", "Git"]},
    ],
    "certifications": [],
    "other": [],
}

DESCRIPTION = (
    "We're hiring a backend engineer. You'll build APIs in Python with Flask and PostgreSQL, "
    "and work with Kubernetes. Questions? Contact Jane Doe, recruiter, at jane.doe@acme.io or "
    "(512) 555-0142. Accommodation requests: accommodation@acme.io. " + "More text. " * 30
)


@pytest.fixture
def master() -> dict[str, Any]:
    return copy.deepcopy(MASTER)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "JobHunt"
    monkeypatch.setenv("JOBHUNT_HOME", str(root))
    config.init_home(root)
    return root


class FakeAsk:
    """Answers by schema: the first required key tells which prompt it is."""

    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.score: dict[str, Any] = {
            "fit": 82,
            "reasons": "Strong Python and Flask match.",
            "keywords": ["Python", "Flask", "PostgreSQL", "Kubernetes"],
            "watch_out": "",
            "recruiter_name": "Jane Doe",
            "recruiter_email": "jane.doe@acme.io",
            "recruiter_phone": "(512) 555-0142",
        }
        self.tailor: dict[str, Any] = {
            "summary": "Engineer with 2 years building Python APIs.",
            "experience": [
                {
                    "source": 0,
                    "bullets": [
                        "Built REST APIs in Python and Flask for 40 teams",
                        "Wrote SQL reports in PostgreSQL",
                    ],
                },
            ],
            "projects": [{"source": 0, "bullets": ["Minimax engine in Python"]}],
            "skills": [{"category": "Backend", "items": ["Python", "Flask", "PostgreSQL"]}],
            "changes": "Led with backend work.",
        }

    def __call__(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        self.prompts.append(prompt)
        required = schema["required"]
        if "fit" in required:
            return copy.deepcopy(self.score)
        if "changes" in required:
            return copy.deepcopy(self.tailor)
        return copy.deepcopy(MASTER)


@pytest.fixture
def ask() -> FakeAsk:
    return FakeAsk()


def scrape_rows(**_: Any) -> list[dict[str, Any]]:
    base = {
        "site": "indeed",
        "company": "Acme",
        "location": "Austin, TX",
        "is_remote": False,
        "min_amount": 95000.0,
        "max_amount": 120000.0,
        "interval": "yearly",
        "currency": "USD",
        "description": DESCRIPTION,
        "date_posted": "2026-12-05",
        "job_url_direct": float("nan"),
    }
    return [
        {**base, "job_url": "https://www.indeed.com/viewjob?jk=1", "title": "Backend Engineer"},
        {
            **base,
            "job_url": "https://www.linkedin.com/jobs/view/2?trk=x",
            "title": "Senior Backend Engineer",
        },
        {
            **base,
            "job_url": "https://www.linkedin.com/jobs/view/3",
            "title": "Data Engineer",
            "company": "Other",
            "description": float("nan"),
        },
        {
            **base,
            "job_url": "https://example.com/4",
            "title": "Python Developer",
            "company": "Low Pay",
            "min_amount": 20.0,
            "max_amount": 25.0,
            "interval": "hourly",
        },
    ]


@pytest.fixture(autouse=True)
def no_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    """LinkedIn and Workday wait between requests, and a retry waits; tests don't."""
    from jobhunt import discover, search, sources

    monkeypatch.setattr(search, "LINKEDIN_PAUSE", (0.0, 0.0))
    monkeypatch.setattr(sources, "WORKDAY_PAUSE", 0.0)
    monkeypatch.setattr(discover, "RETRY_PAUSE", 0.0)
    monkeypatch.setattr(discover, "MIN_GAP", {})


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests use fake fetchers only: any real web request fails loudly."""
    import requests

    def refuse(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(requests, "get", refuse)
    monkeypatch.setattr(requests, "post", refuse)
    monkeypatch.setattr(requests.Session, "request", refuse)
