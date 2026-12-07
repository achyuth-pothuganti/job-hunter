"""Connect Claude: the MCP server's tools, and installing it into Claude's settings."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from conftest import scrape_rows
from test_posting import DICE_HTML, POSTING, Ask
from test_web import board  # noqa: F401  (fixture)

from jobhunt import claude_mcp, cli, config, explore
from jobhunt.app import App
from jobhunt.posting import Reader

PAGE = DICE_HTML.replace("{json}", json.dumps(POSTING))


@pytest.fixture
def tools(home: Path, master: dict[str, Any]) -> Iterator[claude_mcp.Tools]:
    (home / "resume" / "resume.json").write_text(json.dumps(master))
    cfg = config.load(home)
    cfg.search_terms, cfg.locations, cfg.min_salary = ["backend"], ["Austin"], 60000
    app = App(cfg, Ask(), scrape=scrape_rows)
    listings = explore.ListingStore(explore.store_path(cfg))
    t = claude_mcp.Tools(
        app,
        listings,
        reader_factory=lambda ask: Reader(ask, fetch=lambda _u: PAGE),
        agents=home / "agents",
    )
    yield t
    listings.close()
    app.close()


def call(server: Any, name: str, args: dict[str, Any] | None = None) -> Any:
    result = asyncio.run(server.call_tool(name, args or {}))
    return result.structured_content


def test_tools_offered_and_nothing_that_applies(tools: claude_mcp.Tools) -> None:
    server = claude_mcp.build_server(tools)
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert names == set(claude_mcp.status(tools.app.cfg)["tools"])
    assert not any(w in n for n in names for w in ("apply", "submit", "send"))


def test_board_tools(tools: claude_mcp.Tools, capsys: pytest.CaptureFixture[str]) -> None:
    server = claude_mcp.build_server(tools)
    tools.app.run()  # one job found, scored and tailored
    capsys.readouterr()
    jobs = call(server, "list_jobs", {"status": "ready"})
    assert jobs["count"] == 1
    job_id = jobs["jobs"][0]["id"]
    shown = call(server, "show_job", {"id": job_id})
    assert shown["recruiter"]["email"] == "jane.doe@acme.io"
    assert shown["meets_apply_rule"] is True  # no ATS minimum here
    assert "fit_reasons" in shown and shown["description"]

    t = call(server, "tailor", {"id": job_id})
    assert t["resume"].endswith(".docx") and "honesty" in t

    marked = call(server, "mark", {"id": job_id, "status": "applied", "note": "via Dice"})
    assert marked["job"]["applied"] == date.today().isoformat()
    assert "via Dice" in (tools.app.require(job_id).notes or "")
    up = call(server, "followed_up", {"id": job_id})
    assert up["next_follow_up"] and tools.app.require(job_id).follow_ups == 1
    call(server, "mark", {"id": job_id, "status": "interviewing"})
    stats = call(server, "stats")["total"]
    assert (stats["applied"], stats["answered"], stats["interviews"]) == (1, 1, 1)
    assert "ready" in call(server, "today")

    # stdout is the MCP channel: nothing may be printed there.
    assert capsys.readouterr().out == ""


def test_errors_are_plain(tools: claude_mcp.Tools) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    server = claude_mcp.build_server(tools)
    with pytest.raises(ToolError, match="no job #999"):
        call(server, "show_job", {"id": 999})
    with pytest.raises(ToolError, match="Unknown status"):
        call(server, "list_jobs", {"status": "hired"})
    with pytest.raises(ToolError, match="https://"):
        call(server, "add_job", {"link": "dice.com/job"})


def test_apply_rule_still_holds(tools: claude_mcp.Tools) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    tools.app.cfg.min_ats_to_apply = 99
    tools.app.run()
    [job] = tools.app.store.list()
    with pytest.raises(ToolError, match="your minimum is 99%"):
        call(claude_mcp.build_server(tools), "mark", {"id": job.id, "status": "applied"})
    assert tools.app.require(job.id).status == "ready"


def test_explore_search_and_add(tools: claude_mcp.Tools) -> None:
    server = claude_mcp.build_server(tools)
    today = date.today().isoformat()
    items = [
        explore.Listing(url="https://www.dice.com/job-detail/1", source="dice",
                        title="Python Developer", company="EmployVision", location="Remote",
                        job_type="Contract", posted=today),
        explore.Listing(url="https://x.io/2", source="jobicy", title="Java Engineer",
                        company="Other", location="Remote", posted=today),
        explore.Listing(url="https://x.io/3", source="dice", title="Python Developer",
                        company="Onsite Co", location="Austin, TX", job_type="Contract",
                        posted="2020-01-01"),
    ]  # fmt: skip
    tools.listings.save([explore._finish(i) for i in items], today=today)
    found = call(server, "search_explore", {"query": "python"})
    assert found["matching"] == 2
    found = call(
        server,
        "search_explore",
        {"query": "python", "filters": {"remote": True, "contract": True, "posted_within_days": 7}},
    )
    assert [r["company"] for r in found["listings"]] == ["EmployVision"]
    added = call(server, "add_listing", {"id": found["listings"][0]["id"]})
    assert "1 new job" in added["summary"] and added["job"]["fit"] == 82
    # On the board now, so hidden by default.
    assert (
        call(server, "search_explore", {"query": "python", "filters": {"remote": True}})["matching"]
        == 0
    )


def test_add_job_by_link_and_text(tools: claude_mcp.Tools) -> None:
    server = claude_mcp.build_server(tools)
    out = call(server, "add_job", {"link": "https://www.dice.com/job-detail/abc"})
    assert out["new"] and out["job"]["company"] == "EmployVision"
    again = call(server, "add_job", {"link": "https://www.dice.com/job-detail/abc"})
    assert not again["new"] and "Already" in again["summary"]
    text = call(server, "add_job", {"text": "Python developer wanted at Acme. " * 20})
    assert text["new"] and text["job"]["title"] == "Python Developer"


def test_install_merges_and_backs_up(home: Path, tmp_path: Path) -> None:
    cfg = config.load(home)
    path = tmp_path / "Claude" / "claude_desktop_config.json"
    done = claude_mcp.install_desktop(cfg, path)  # no file yet
    assert done["backup"] is None and not done["updated"]
    entry = json.loads(path.read_text())["mcpServers"]["jobhunt"]
    assert entry["args"] == ["-m", "jobhunt.cli", "mcp"]
    assert entry["env"]["JOBHUNT_HOME"] == str(home)

    other = {"command": "npx", "args": ["other-server"]}
    path.write_text(json.dumps({"mcpServers": {"other": other}, "theme": "dark"}))
    before = path.read_text()
    done = claude_mcp.install_desktop(cfg, path)
    data = json.loads(path.read_text())
    assert data["mcpServers"]["other"] == other and data["theme"] == "dark"
    assert "jobhunt" in data["mcpServers"]
    assert Path(done["backup"]).read_text() == before
    assert claude_mcp.install_desktop(cfg, path)["updated"]

    path.write_text("{ not json")
    with pytest.raises(ValueError, match="Nothing was changed"):
        claude_mcp.install_desktop(cfg, path)
    assert path.read_text() == "{ not json"


def test_cli_install(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "claude_desktop_config.json"
    monkeypatch.setattr(claude_mcp, "desktop_config_path", lambda: path)
    assert cli.main(["mcp", "--install"]) == 0
    out = capsys.readouterr().out
    assert str(path) in out and "Quit and reopen Claude Desktop" in out
    assert "claude mcp add --transport stdio --scope user" in out
    assert "jobhunt -- " in out and "-m jobhunt.cli mcp" in out
    assert claude_mcp._has_server(path)


def test_settings_shows_claude_status(board: Any, tmp_path: Path) -> None:  # noqa: F811
    b, c, _ = board
    b.claude_desktop = tmp_path / "desktop.json"
    b.claude_code = tmp_path / "code.json"
    s = c.get("/api/connections")["claude"]
    assert s["sdk"] and not s["desktop"] and not s["code"]
    assert s["install"] == "jobhunt mcp --install"
    claude_mcp.install_desktop(b.cfg, b.claude_desktop)
    b.claude_code.write_text(json.dumps({"mcpServers": {"jobhunt": {}}}))
    s = c.get("/api/connections")["claude"]
    assert s["desktop"] and s["code"]
