from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from conftest import DESCRIPTION, FakeAsk

from jobhunt import cli, config
from jobhunt.app import App
from jobhunt.posting import (
    EXTRACT_SCHEMA,
    PostingError,
    Reader,
    from_jsonld,
    from_linkedin,
    from_text,
    linkedin_id,
)

DICE_HTML = """<html><head>
<script type="application/ld+json">{json}</script></head><body>Dice</body></html>"""

POSTING = {
    "@context": "https://schema.org",
    "@type": "JobPosting",
    "title": "Senior Python Developer  (Remote)",
    "hiringOrganization": {"@type": "Organization", "name": "EmployVision"},
    "employmentType": "CONTRACTOR",
    "jobLocationType": "TELECOMMUTE",
    "datePosted": "2026-12-04T10:00:00Z",
    "baseSalary": {
        "@type": "MonetaryAmount",
        "currency": "USD",
        "value": {"minValue": 70, "maxValue": 85, "unitText": "HOUR"},
    },
    "description": "<p>" + DESCRIPTION + "</p><ul><li>Python</li><li>Flask</li></ul>",
}

LINKEDIN_HTML = """<section>
<h2 class="top-card-layout__title">Python Backend Engineer (Contract)</h2>
<a class="topcard__org-name-link" href="#"> Acme Corp </a>
<span class="topcard__flavor--bullet"> United States (Remote) </span>
<div class="show-more-less-html__markup"><p>{desc}</p></div>
<ul><li class="description__job-criteria-item">
<h3>Employment type</h3><span>Contract</span></li></ul>
</section>"""


def test_jsonld_reads_a_dice_style_page() -> None:
    job = from_jsonld(
        DICE_HTML.replace("{json}", json.dumps(POSTING)), "https://www.dice.com/job-detail/x"
    )
    assert job is not None
    assert job.title == "Senior Python Developer (Remote)" and job.company == "EmployVision"
    assert job.job_type == "contract" and job.remote is True
    assert job.salary == "$70-$85 hourly" and job.date_posted == "2026-12-04"
    assert "jane.doe@acme.io" in (job.description or "") and "* Python" in (job.description or "")
    assert job.site == "dice.com"


def test_jsonld_inside_graph_and_lists() -> None:
    wrapped = {"@context": "x", "@graph": [{"@type": "WebPage"}, POSTING]}
    assert from_jsonld(DICE_HTML.replace("{json}", json.dumps(wrapped)), "u") is not None
    assert from_jsonld(DICE_HTML.replace("{json}", json.dumps([POSTING])), "u") is not None
    assert from_jsonld(DICE_HTML.replace("{json}", "{not json"), "u") is None
    assert from_jsonld("<html>no data</html>", "u") is None


def test_linkedin_ids() -> None:
    assert linkedin_id("https://www.linkedin.com/jobs/view/4497752479/?trk=x") == "4497752479"
    assert linkedin_id("https://www.linkedin.com/jobs/view/python-dev-at-acme-4497752479") == (
        "4497752479"
    )
    assert linkedin_id(
        "https://www.linkedin.com/jobs/collections/recommended/?currentJobId=123456"
    ) == ("123456")
    assert linkedin_id("https://www.dice.com/job-detail/abc") is None


def test_linkedin_page() -> None:
    job = from_linkedin(LINKEDIN_HTML.replace("{desc}", DESCRIPTION), "https://li/1")
    assert job is not None
    assert (job.title, job.company, job.job_type, job.remote) == (
        "Python Backend Engineer (Contract)",
        "Acme Corp",
        "contract",
        True,
    )
    assert from_linkedin("<html>sign in</html>", "u") is None


class Ask(FakeAsk):
    def __call__(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        if schema is EXTRACT_SCHEMA:
            self.prompts.append(prompt)
            return {
                "title": "Python Developer",
                "company": "Acme",
                "location": "",
                "remote": "yes",
                "job_type": "contract",
                "salary": "$70/hr",
            }
        return super().__call__(prompt, schema)


def test_from_text_and_stable_id() -> None:
    a = from_text(Ask(), DESCRIPTION)
    b = from_text(Ask(), "  " + DESCRIPTION.replace(" ", "  "))
    assert a.title == "Python Developer" and a.remote is True and a.job_type == "contract"
    assert a.url.startswith("pasted:") and a.url == b.url  # same text, same id
    with pytest.raises(PostingError, match="too short"):
        from_text(Ask(), "Python dev wanted")


def test_reader_paths() -> None:
    pages = {
        "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/4497752479": LINKEDIN_HTML.replace(
            "{desc}", DESCRIPTION
        ),
        "https://dice.com/job-detail/1": DICE_HTML.replace("{json}", json.dumps(POSTING)),
        "https://careers.example.com/2": "<html><body><nav>menu</nav><main>"
        + DESCRIPTION * 2
        + "</main></body></html>",
        "https://blank.example.com/3": "<html><body>Please sign in</body></html>",
    }
    reader = Reader(Ask(), fetch=pages.__getitem__)
    li = reader.from_url("https://www.linkedin.com/jobs/view/4497752479/?trk=abc")
    assert li.url == "https://www.linkedin.com/jobs/view/4497752479"
    assert reader.from_url("https://dice.com/job-detail/1").company == "EmployVision"
    plain = reader.from_url("https://careers.example.com/2")  # no JSON-LD: page text + Claude
    assert plain.title == "Python Developer" and "menu" not in (plain.description or "")
    with pytest.raises(PostingError, match="no readable"):
        reader.from_url("https://blank.example.com/3")
    with pytest.raises(PostingError, match="isn't a web link"):
        reader.from_url("dice.com/job")


# --- the command -------------------------------------------------------------------------


@pytest.fixture
def app(home: Path, master: dict[str, Any]) -> App:
    (home / "resume" / "resume.json").write_text(json.dumps(master))
    cfg = config.load(home)
    cfg.remote_only, cfg.job_type = True, "contract"
    return App(cfg, Ask(), say=lambda _: None)


def test_cli_add_link_then_duplicate(
    app: App, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    page = DICE_HTML.replace("{json}", json.dumps(POSTING))
    monkeypatch.setattr("jobhunt.posting.fetch_html", lambda _u: page)
    monkeypatch.setattr(
        Reader,
        "__init__",
        lambda self, ask, fetch=None: (
            setattr(self, "ask", ask),
            setattr(self, "fetch", lambda _u: page),
        )[0],
    )
    monkeypatch.setattr(cli, "_app", lambda _a: (app, cli.ClaudeCLI()))

    assert cli.main(["add", "https://www.dice.com/job-detail/abc?src=feed"]) == 0
    out = capsys.readouterr().out
    assert "#1 Senior Python Developer (Remote) at EmployVision" in out and "Fit 82/100" in out
    assert "Heads up" not in out and "jobhunt tailor 1" in out
    job = app.require(1)
    assert job.status == "scored" and job.search == "added by you"
    assert app.cfg.sheet_path.exists()

    assert cli.main(["add", "https://www.dice.com/job-detail/abc"]) == 0
    assert "Already in your list as #1" in capsys.readouterr().out
    assert len(app.store.list()) == 1


def test_cli_add_blocked_link_falls_back_to_clipboard(
    app: App, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def blocked(_u: str) -> str:
        raise PostingError("the site blocked the request (HTTP 429)")

    monkeypatch.setattr(
        Reader,
        "__init__",
        lambda self, ask, fetch=None: (setattr(self, "ask", ask), setattr(self, "fetch", blocked))[
            0
        ],
    )
    monkeypatch.setattr(cli, "_app", lambda _a: (app, cli.ClaudeCLI()))

    assert cli.main(["add", "https://www.linkedin.com/jobs/view/123456"]) == 0
    assert "jobhunt add 'https://www.linkedin.com/jobs/view/123456' --clipboard" in (
        capsys.readouterr().out
    )
    assert app.store.list() == []

    monkeypatch.setattr(cli, "_clipboard", lambda: DESCRIPTION)
    assert cli.main(["add", "https://www.linkedin.com/jobs/view/123456", "--clipboard"]) == 0
    out = capsys.readouterr().out
    assert "using the text you copied instead" in out and "#1 Python Developer at Acme" in out
    assert app.require(1).url == "https://www.linkedin.com/jobs/view/123456"


def test_cli_add_warns_when_not_remote_contract(
    app: App, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    onsite = POSTING | {
        "title": "Senior Python Developer",
        "jobLocationType": "",
        "employmentType": "FULL_TIME",
        "jobLocation": {"address": {"addressLocality": "Dallas", "addressRegion": "TX"}},
    }
    page = DICE_HTML.replace("{json}", json.dumps(onsite))
    monkeypatch.setattr(
        Reader,
        "__init__",
        lambda self, ask, fetch=None: (
            setattr(self, "ask", ask),
            setattr(self, "fetch", lambda _u: page),
        )[0],
    )
    monkeypatch.setattr(cli, "_app", lambda _a: (app, cli.ClaudeCLI()))
    assert cli.main(["add", "https://dice.com/job-detail/z"]) == 0
    out = capsys.readouterr().out
    assert "doesn't clearly say remote" in out and "doesn't look like a contract role" in out


def test_cli_add_needs_input(
    app: App, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "_app", lambda _a: (app, cli.ClaudeCLI()))
    assert cli.main(["add"]) == 0
    assert "Give a job link" in capsys.readouterr().out


def test_zero_salary_means_not_listed() -> None:
    zero = POSTING | {"baseSalary": {"currency": "USD", "value": {"value": "$00 - $00"}}}
    job = from_jsonld(DICE_HTML.replace("{json}", json.dumps(zero)), "u")
    assert job is not None and job.salary is None
