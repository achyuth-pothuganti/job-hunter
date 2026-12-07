"""The board's server: real HTTP on a spare port, fake Claude, fake job pages."""

from __future__ import annotations

import http.client
import json
import shutil
import socket
import subprocess
import threading
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from conftest import DESCRIPTION, scrape_rows
from test_posting import DICE_HTML, POSTING, Ask

from jobhunt import config
from jobhunt.posting import Reader
from jobhunt.web import Board, make_handler


class Client:
    def __init__(self, port: int, key: str) -> None:
        self.port, self.key = port, key

    def call(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        key: str | None = None,
        host: str | None = None,
    ) -> tuple[int, Any, dict[str, str]]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Host": host or f"127.0.0.1:{self.port}"}
        if key is not False:
            headers["X-Jobhunt-Key"] = self.key if key is None else key
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        kind = resp.getheader("Content-Type") or ""
        parsed = json.loads(raw) if "json" in kind else raw.decode()
        return resp.status, parsed, dict(resp.getheaders())

    def get(self, path: str, **kw: Any) -> Any:
        status, data, _ = self.call("GET", path, **kw)
        assert status == 200, data
        return data

    def post(self, path: str, body: Any = None, expect: int = 200) -> Any:
        status, data, _ = self.call("POST", path, body if body is not None else {})
        assert status == expect, data
        return data


@pytest.fixture
def board(home: Path, master: dict[str, Any]) -> Iterator[tuple[Board, Client, list[str]]]:
    (home / "resume" / "resume.json").write_text(json.dumps(master))
    cfg = config.load(home)
    cfg.search_terms, cfg.locations, cfg.min_salary = ["backend"], ["Austin"], 60000
    cfg.min_ats_to_apply = 97
    revealed: list[str] = []
    page = DICE_HTML.replace("{json}", json.dumps(POSTING))
    b = Board(
        cfg,
        Ask,
        reader_factory=lambda ask: Reader(ask, fetch=lambda _u: page),
        reveal=revealed.append,
        scrape=scrape_rows,
    )
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(b, port))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield b, Client(port, b.token), revealed
    server.shutdown()
    server.server_close()
    b.close()


def test_page_carries_the_key_and_strict_headers(board: Any) -> None:
    b, c, _ = board
    status, html, headers = c.call("GET", "/", key=False)
    assert status == 200 and b.token in html and "/static/app.js" in html
    assert "script-src 'self'" in headers["Content-Security-Policy"]
    assert headers["X-Frame-Options"] == "DENY"
    status, js, headers = c.call("GET", "/static/app.js", key=False)
    assert status == 200 and "textContent" in js and "javascript" in headers["Content-Type"]
    assert c.call("GET", "/static/../web.py", key=False)[0] == 404


def test_api_needs_the_key_and_a_local_host(board: Any) -> None:
    _, c, _ = board
    assert c.call("GET", "/api/state", key=False)[0] == 403
    assert c.call("GET", "/api/state", key="wrong")[0] == 403
    assert c.call("GET", "/api/state", host="evil.example:80")[0] == 403  # DNS rebinding
    assert c.call("GET", "/", key=False, host="evil.example:80")[0] == 403
    assert c.call("GET", "/api/nope")[0] == 404
    assert c.call("GET", "/api/jobs/abc")[0] == 404


def test_state_and_details(board: Any) -> None:
    b, c, _ = board
    state = c.get("/api/state")
    assert state["jobs"] == [] and state["resume"]["name"] == "Sam Rivera"
    assert state["settings"]["min_ats_to_apply"] == 97 and state["task"] is None

    b.app.run()  # fake search: one job, scored 82, tailored (ATS 70)
    state = c.get("/api/state")
    [card] = state["jobs"]
    assert card["status"] == "ready" and card["ats"] == 70 and card["can_apply"] is False
    d = c.get(f"/api/jobs/{card['id']}")
    assert d["recruiter_email"] == "jane.doe@acme.io" and d["min_ats"] == 97
    states = {k["term"]: k["state"] for k in d["keywords"]}
    assert states["Python"] == "tailored" and states["Kubernetes"] == "missing"
    assert d["tailored_text"].startswith("Sam Rivera")


def test_apply_rule_holds_everywhere(board: Any) -> None:
    b, c, revealed = board
    b.app.run()
    assert "minimum is 97%" in c.post("/api/jobs/1/apply", expect=409)["error"]
    assert "minimum is 97%" in c.post("/api/jobs/1/status", {"status": "applied"}, 409)["error"]
    assert revealed == []
    b.app.store.update(1, ats=98)
    assert c.post("/api/jobs/1/apply")["url"].startswith("https://www.indeed.com/")
    assert revealed and revealed[0].endswith(".docx")
    d = c.post("/api/jobs/1/status", {"status": "applied"})
    assert d["status"] == "applied" and d["applied"]
    assert c.post("/api/jobs/1/status", {"status": "bogus"}, 400)


def test_notes_and_reveal(board: Any) -> None:
    b, c, revealed = board
    b.app.run()
    d = c.post("/api/jobs/1/note", {"note": "Recruiter called, $80/hr"})
    assert "Recruiter called, $80/hr" in d["notes"]
    c.post("/api/jobs/1/note", {"note": "  "}, 400)
    c.post("/api/jobs/1/reveal")
    assert revealed[-1].endswith(".docx")
    b.app.store.update(1, resume_path="/etc/passwd")
    c.post("/api/jobs/1/reveal", expect=409)  # only files in the tailored folder


def test_add_a_link_runs_in_the_background(board: Any) -> None:
    b, c, _ = board
    task = c.post("/api/add", {"link": "https://www.dice.com/job-detail/x"})
    assert task["state"] == "running" and task["label"] == "Add a job"
    c.post("/api/run", expect=409)  # one task at a time
    b.tasks.wait()
    state = c.get("/api/state")
    assert state["task"]["state"] == "done" and state["task"]["result"]["new"] is True
    [card] = state["jobs"]
    assert card["company"] == "EmployVision" and card["remote"] and card["contract"]
    c.post("/api/add", {"link": "ftp://x"}, 400)
    c.post("/api/add", {}, 400)


def test_add_pasted_text_and_errors_surface(board: Any) -> None:
    b, c, _ = board
    c.post("/api/add", {"text": DESCRIPTION})
    b.tasks.wait()
    assert c.get("/api/state")["task"]["state"] == "done"
    c.post("/api/add", {"text": "too short"})
    b.tasks.wait()
    task = c.get("/api/state")["task"]
    assert task["state"] == "error" and "too short" in task["messages"][-1]


def test_tailor_and_find_jobs_tasks(board: Any) -> None:
    b, c, _ = board
    c.post("/api/run")
    b.tasks.wait()
    task = c.get("/api/state")["task"]
    assert task["state"] == "done", task["messages"]
    assert any("Found 4 postings" in m for m in task["messages"])
    c.post("/api/jobs/1/tailor")
    b.tasks.wait()
    task = c.get("/api/state")["task"]
    assert task["state"] == "done" and task["result"] == {"job_id": 1, "ats": 70}
    c.post("/api/jobs/1/score")
    b.tasks.wait()
    assert c.get("/api/state")["task"]["result"]["fit"] == 82


def test_i_have_this_skill(board: Any) -> None:
    b, c, _ = board
    b.app.run()
    r = c.post("/api/resume/skills", {"skill": "Kubernetes"})
    assert r["added"] is True and r["added_skills"] == ["Kubernetes"]
    assert c.post("/api/resume/skills", {"skill": "kubernetes"})["added"] is False  # known now
    assert c.post("/api/resume/skills", {"skill": "Python"})["added"] is False  # already there
    states = {k["term"]: k["state"] for k in c.get("/api/jobs/1")["keywords"]}
    assert states["Kubernetes"] == "master"  # on the resume; re-tailor to include
    saved = json.loads(b.cfg.resume_json.read_text())
    assert {"category": "Additional skills", "items": ["Kubernetes"]} in saved["skills"]
    r = c.post("/api/resume/skills/remove", {"skill": "Kubernetes"})
    assert r["removed"] is True and r["added_skills"] == []
    c.post("/api/resume/skills", {"skill": ""}, 400)


def test_post_needs_json(board: Any) -> None:
    _, c, _ = board
    conn = http.client.HTTPConnection("127.0.0.1", c.port, timeout=5)
    conn.request(
        "POST",
        "/api/run",
        body="x=1",
        headers={
            "Host": f"127.0.0.1:{c.port}",
            "X-Jobhunt-Key": c.key,
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    assert conn.getresponse().status == 415
    conn.close()


def test_apply_on_required_only(board: Any) -> None:
    b, c, _ = board
    b.app.run()  # required: Python, Flask, PostgreSQL in; Kubernetes missing -> 75 - 5 = 70
    b.cfg.apply_on, b.cfg.min_ats_to_apply = "required", 70
    [card] = c.get("/api/state")["jobs"]
    assert card["ats_required"] == 70 and card["apply_score"] == 70 and card["can_apply"]
    assert c.post("/api/jobs/1/apply")["url"]
    b.cfg.min_ats_to_apply = 97
    err = c.post("/api/jobs/1/status", {"status": "applied"}, 409)["error"]
    assert "70% of the job's required keywords" in err
    b.app.store.update(1, ats_required=None)  # tailored before this score existed
    assert "Re-tailor #1" in c.post("/api/jobs/1/apply", expect=409)["error"]


def test_board_script_parses() -> None:
    """A syntax error blanks the whole board, so check the script the way a browser would."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    script = Path(__file__).parent.parent / "src" / "jobhunt" / "static" / "app.js"
    result = subprocess.run([node, "--check", str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_key_survives_a_restart(home: Path, master: dict[str, Any]) -> None:
    (home / "resume" / "resume.json").write_text(json.dumps(master))
    cfg = config.load(home)
    first = Board(cfg, Ask, scrape=scrape_rows)
    second = Board(cfg, Ask, scrape=scrape_rows)
    try:
        assert first.token == second.token and len(first.token) >= 32
        assert (home / ".board-key").stat().st_mode & 0o077 == 0  # only you can read it
    finally:
        first.close()
        second.close()
