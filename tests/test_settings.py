"""The board's Settings page: config.yaml written back safely."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from conftest import scrape_rows
from test_posting import Ask
from test_web import board  # noqa: F401  (fixture)

from jobhunt import config, settings_file
from jobhunt.app import App, RunSummary

STATIC = Path(__file__).parent.parent / "src" / "jobhunt" / "static"


def test_save_keeps_comments_and_a_backup(home: Path) -> None:
    path = home / "config.yaml"
    path.chmod(0o600)
    before = path.read_text()
    cfg = settings_file.save(
        home,
        {
            "search_terms": ["python developer", "django developer"],
            "remote_only": True,
            "job_type": "contract",
            "exclude_title_words": ["senior", "lead"],
            "hours_old": "24",
            "min_ats_to_apply": 90,
            "apply_on": "required",
            "resume_mode": "off",
        },
    )
    assert cfg.search_terms == ["python developer", "django developer"]
    assert cfg.remote_only and cfg.job_type == "contract" and cfg.hours_old == 24
    assert cfg.min_ats_to_apply == 90 and cfg.apply_on == "required"
    assert cfg.resume_mode == "off"
    text = path.read_text()
    assert "# What to search for. Every search term is tried in every location." in text
    assert "remote_only: true           # true: only clearly remote jobs" in text
    assert "exclude_title_words: [senior, lead]" in text
    assert 'resume_mode: "off"' in text  # a bare off would read as false
    assert (home / "config.yaml.bak").read_text() == before
    assert path.stat().st_mode & 0o777 == 0o600
    assert config.load(home).resume_mode == "off"


def test_unknown_or_bad_values_write_nothing(home: Path) -> None:
    path = home / "config.yaml"
    before = path.read_text()
    bad: list[tuple[dict[str, Any], str]] = [
        ({"min_ats_to_apply": 50, "auto_approve": True}, "Unknown settings: auto_approve"),
        ({"model": "opus"}, "Unknown settings: model"),
        ({"resume_mode": "aggressive"}, "resume_mode must be one of: honest, off"),
        ({"min_ats_to_apply": 150}, "from 0 to 100"),
        ({"apply_on": "maybe"}, "one of: all, required"),
        ({"remote_only": "yes"}, "true or false"),
        ({"resume_max_pages": 0}, "from 1 to 8"),
        ({}, "Nothing to save"),
    ]
    for changes, message in bad:
        with pytest.raises(ValueError, match=message):
            settings_file.save(home, changes)
    # Values that pass alone but make a config that wouldn't load.
    with pytest.raises(config.ConfigError, match="search_terms"):
        settings_file.save(home, {"search_terms": []})
    assert path.read_text() == before
    assert not (home / "config.yaml.bak").exists()


def test_resume_mode_in_the_file(home: Path) -> None:
    path = home / "config.yaml"
    path.write_text(path.read_text() + "resume_mode: off\n")  # bare YAML off
    assert config.load(home).resume_mode == "off"
    path.write_text(path.read_text().replace("resume_mode: off", "resume_mode: aggressive"))
    with pytest.raises(config.ConfigError, match="no other mode"):
        config.load(home)


def test_resume_mode_off_never_tailors_by_itself(home: Path, master: dict[str, Any]) -> None:
    (home / "resume" / "resume.json").write_text(json.dumps(master))
    settings_file.save(home, {"resume_mode": "off", "search_terms": ["backend"]})
    cfg = config.load(home)
    cfg.locations, cfg.min_salary = ["Austin"], 60000
    app = App(cfg, Ask(), scrape=scrape_rows, say=lambda _m: None)
    try:
        summary = app.run()
        assert summary.scored == 1 and summary.tailored == []
        [job] = app.store.list()
        app.tailor(job)  # when you ask, it still tailors
        assert app.require(job.id).resume_path
        cfg.resume_mode = "honest"
        app.store.update(job.id, status="scored", resume_path=None)
        s = RunSummary()
        app.tailor_best(s)
        assert s.tailored == [job.id]
    finally:
        app.close()


def test_settings_page(board: Any, tmp_path: Path) -> None:  # noqa: F811
    b, c, _ = board
    b.launch_agents = tmp_path / "agents"  # not this Mac's real schedule
    page = c.get("/api/settings")
    assert page["values"]["min_ats_to_apply"] == 97 and page["values"]["resume_mode"] == "honest"
    assert set(page["values"]) == set(settings_file.EDITABLE)
    assert page["schedule"]["on"] is False
    b.app.run()
    [job] = b.app.store.list()
    b.app.store.update(job.id, ats=80, ats_required=80)
    c.post(f"/api/jobs/{job.id}/apply", expect=409)  # 80 < 97
    saved = c.post("/api/settings", {"values": {"min_ats_to_apply": 75, "search_terms": ["x"]}})
    assert saved["values"]["min_ats_to_apply"] == 75
    assert c.get("/api/state")["settings"]["min_ats_to_apply"] == 75  # used right away
    c.post(f"/api/jobs/{job.id}/apply")  # 80 >= 75 now
    c.post("/api/settings", {"values": {"surprise": 1}}, 400)
    c.post("/api/settings", {"values": {"resume_mode": "aggressive"}}, 400)
    assert c.get("/api/settings")["values"]["min_ats_to_apply"] == 75


def test_the_page_offers_no_aggressive_mode() -> None:
    script = (STATIC / "app.js").read_text().lower()
    assert "aggressive" not in script and "auto-approve" not in script
    assert "auto_approve" not in script
    assert set(config.RESUME_MODES) == {"honest", "off"}
