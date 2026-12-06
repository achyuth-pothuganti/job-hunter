"""The whole pipeline with a fake job board and a fake Claude."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeAsk, scrape_rows
from openpyxl import load_workbook

from jobhunt import cli, config
from jobhunt.app import App


@pytest.fixture
def app(home: Path, ask: FakeAsk, master: dict[str, Any]) -> App:
    (home / "resume" / "resume.json").write_text(json.dumps(master))
    cfg = config.load(home)
    cfg.search_terms, cfg.locations, cfg.min_salary = ["backend"], ["Austin"], 60000
    return App(cfg, ask, scrape=scrape_rows, say=lambda _: None)


def test_run_end_to_end(app: App) -> None:
    summary = app.run()
    assert summary.added == 1 and summary.scored == 1 and summary.tailored == [1]

    job = app.require(1)
    assert job.status == "ready" and job.fit == 82
    assert job.recruiter_email == "jane.doe@acme.io"
    assert job.resume_path and Path(job.resume_path).exists()
    assert Path(job.resume_path).with_suffix(".txt").read_text().startswith("Sam Rivera")
    assert job.ats == 75 - 5  # Kubernetes missing; tiny resume flagged as short
    assert "Missing: Kubernetes" in (job.ats_notes or "")

    # A second run finds nothing new and doesn't re-score.
    again = app.run()
    assert again.added == 0 and again.scored == 0

    job = app.mark(1, "applied", "Sent via company site")
    assert job.applied and job.notes == "Sent via company site"

    ws = load_workbook(app.cfg.sheet_path)["Jobs"]
    header = [c.value for c in ws[1]]
    row = dict(zip(header, [c.value for c in ws[2]], strict=True))
    assert row["Status"] == "applied" and row["Company"] == "Acme"
    assert row["Recruiter email"] == "jane.doe@acme.io" and row["Applied"] == job.applied
    assert row["Link"] == "Open" and ws.cell(row=2, column=header.index("Link") + 1).hyperlink


def test_low_fit_is_skipped_not_tailored(app: App, ask: FakeAsk) -> None:
    ask.score["fit"] = 30
    summary = app.run()
    assert summary.tailored == [] and app.require(1).status == "skipped"


def test_import_resume_keeps_previous(app: App, master: dict[str, Any], tmp_path: Path) -> None:
    src = tmp_path / "cv.md"
    src.write_text(json.dumps(master))  # any text with the same facts
    warnings = app.import_resume(src)
    assert warnings == []
    assert app.cfg.resume_json.with_suffix(".previous.json").exists()


def test_cli_commands(
    app: App, home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    app.run()
    opened: list[tuple[str, bool]] = []
    monkeypatch.setattr(cli, "_app", lambda _a: (app, cli.ClaudeCLI()))
    monkeypatch.setattr(cli, "_open", lambda t, reveal=False: opened.append((t, reveal)))

    assert cli.main(["list"]) == 0
    assert "Backend Engineer" in capsys.readouterr().out

    monkeypatch.setattr("builtins.input", lambda _p: "y")
    assert cli.main(["apply", "1"]) == 0
    out = capsys.readouterr().out
    assert "press Submit yourself" in out and "Marked as applied" in out
    assert opened[0] == ("https://www.indeed.com/viewjob?jk=1", False)
    assert opened[1][1] is True  # resume revealed in Finder
    assert app.require(1).status == "applied"

    assert cli.main(["mark", "1", "interviewing", "--note", "Phone screen Tue"]) == 0
    assert cli.main(["show", "1"]) == 0
    assert "Phone screen Tue" in capsys.readouterr().out
    assert cli.main(["show", "99"]) == 1
    assert cli.main(["sheet", "--no-open"]) == 0


def test_apply_not_confirmed(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    app.run()
    monkeypatch.setattr(cli, "_app", lambda _a: (app, cli.ClaudeCLI()))
    monkeypatch.setattr(cli, "_open", lambda *a, **k: None)
    monkeypatch.setattr("builtins.input", lambda _p: "")
    assert cli.main(["apply", "1"]) == 0
    assert app.require(1).status == "ready" and app.require(1).applied is None


def test_cli_without_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("JOBHUNT_HOME", str(tmp_path / "none"))
    assert cli.main(["list"]) == 1
    assert "jobhunt init" in capsys.readouterr().err


def test_apply_blocked_below_min_ats(
    app: App, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    app.run()  # ATS 70 for the fixture job
    app.cfg.min_ats_to_apply = 97
    opened: list[str] = []
    monkeypatch.setattr(cli, "_app", lambda _a: (app, cli.ClaudeCLI()))
    monkeypatch.setattr(cli, "_open", lambda t, reveal=False: opened.append(t))
    monkeypatch.setattr("builtins.input", lambda _p: "y")
    assert cli.main(["apply", "1"]) == 0
    assert "Not opening it: #1 matches 70% of the job's keywords" in capsys.readouterr().out
    assert opened == [] and app.require(1).status == "ready"
