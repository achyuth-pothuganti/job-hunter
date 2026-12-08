"""The Fill application helper's side on the board."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

from test_web import board  # noqa: F401  (fixture)

from jobhunt import fill
from jobhunt.db import Job


def test_profile_from_master(master: dict[str, Any]) -> None:
    master["name"] = "SAM RIVERA"
    p = fill.profile(master)
    assert (p["full_name"], p["first_name"], p["last_name"]) == ("Sam Rivera", "Sam", "Rivera")
    assert p["github"] == "https://github.com/samr" and p["linkedin"] == ""


def test_answers_are_saved_privately(home: Path) -> None:
    assert fill.load_answers(home)["hourly_rate"] == ""
    saved = fill.save_answers(home, {"hourly_rate": " 75 ", "need_sponsorship": "No", "x": "y"})
    assert saved["hourly_rate"] == "75" and "x" not in saved
    assert fill.load_answers(home)["need_sponsorship"] == "No"
    assert fill.answers_path(home).stat().st_mode & 0o077 == 0


def test_match_job() -> None:
    dice = Job(
        url="https://www.dice.com/job-detail/eea902d2-b3af-423f-a723-959a588e7f16", title="A"
    )
    gh = Job(url="https://job-boards.greenhouse.io/acme/jobs/8771512002", title="B")
    jobs = [dice, gh]
    assert fill.match_job(jobs, ["https://job-boards.greenhouse.io/acme/jobs/8771512002/"]) is gh
    apply_page = "https://www.dice.com/job-applications/eea902d2-b3af-423f-a723-959a588e7f16/wizard"
    assert fill.match_job(jobs, [apply_page]) is dice
    assert (
        fill.match_job(jobs, ["https://boards.greenhouse.io/embed/job_app?token=8771512002"]) is gh
    )
    assert fill.match_job(jobs, ["https://example.com/careers"]) is None


def test_match_a_workday_application() -> None:
    job = Job(
        url="https://acme.wd5.myworkdayjobs.com/Careers/job/Remote-USA/Python-Engineer_R-1234",
        title="Python Engineer",
    )
    other = Job(url="https://acme.wd5.myworkdayjobs.com/Careers/job/Austin/Design_R-99", title="D")
    jobs = [other, job]
    base = "https://acme.wd5.myworkdayjobs.com"
    for page in (
        f"{base}/en-US/Careers/job/Remote-USA/Python-Engineer_R-1234/apply/applyManually",
        f"{base}/Careers/job/Remote-USA/Python-Engineer_R-1234/apply",
        f"{base}/en-US/Careers/job/Remote-USA/Python-Engineer_R-1234",
    ):
        assert fill.match_job(jobs, [page]) is job, page
    assert fill.match_job(jobs, [f"{base}/en-US/Careers/job/Remote-USA/Other_R-5/apply"]) is None
    # elsewhere, /apply still makes a different page
    gh = Job(url="https://example.com/careers/jobs/7", title="E")
    assert fill.match_job([gh], ["https://example.com/en-US/careers/jobs/7/apply"]) is None


def test_extension_folder(home: Path) -> None:
    out = fill.write_extension(home, "http://127.0.0.1:8790", "k" * 40)
    assert {"manifest.json", "background.js", "fill.js", "config.js"} <= {
        p.name for p in out.iterdir()
    }
    assert "k" * 40 in (out / "config.js").read_text()
    assert (out / "config.js").stat().st_mode & 0o077 == 0
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["manifest_version"] == 3 and "scripting" in manifest["permissions"]


def test_fill_endpoint(board: Any) -> None:  # noqa: F811
    b, c, _ = board
    b.app.run()  # one job, tailored, ATS 70 (below 97)
    [card] = c.get("/api/state")["jobs"]
    job = b.app.store.get(card["id"])
    assert c.post("/api/fill", {"url": "https://example.com/apply"})["needs_pick"] is True
    blocked = c.post("/api/fill", {"url": job.url})
    assert "minimum is 97%" in blocked["blocked"] and "profile" not in blocked
    b.app.store.update(job.id, ats=98, ats_required=98)
    ok = c.post("/api/fill", {"url": job.url})
    assert ok["job"]["id"] == job.id and ok["profile"]["email"] == "sam@example.com"
    assert ok["resume"]["name"] == "Sam Rivera Resume.docx"
    assert base64.b64decode(ok["resume"]["base64"])[:2] == b"PK"  # a .docx is a zip
    # After Apply… on the board, an unrecognised page (a company form) defaults to that job.
    c.post(f"/api/jobs/{job.id}/apply")
    assert c.post("/api/fill", {"url": "https://acme.example/apply"})["job"]["id"] == job.id
    b.app.store.update(job.id, resume_path="/etc/passwd")
    assert "isn't there" in c.post("/api/fill", {"job_id": job.id})["blocked"]


def test_answers_endpoints(board: Any) -> None:  # noqa: F811
    _, c, revealed = board
    fields = c.get("/api/answers")["fields"]
    assert fields[0]["key"] == "authorized_us" and all(f["value"] == "" for f in fields)
    saved = c.post("/api/answers", {"answers": {"hourly_rate": "80"}})["fields"]
    assert next(f["value"] for f in saved if f["key"] == "hourly_rate") == "80"
    c.post("/api/extension")
    assert revealed[-1].endswith("chrome-extension")


def test_linkedin_easy_apply_is_off_until_you_turn_it_on(board: Any, home: Path) -> None:  # noqa: F811
    _, c, _ = board
    assert fill.load_options(home) == {"linkedin_easy_apply": False}
    assert c.get("/api/answers")["options"]["linkedin_easy_apply"] is False
    got = c.post("/api/fill", {"url": "https://www.linkedin.com/jobs/view/123"})
    assert got["linkedin_easy_apply"] is False
    c.post("/api/answers", {"answers": {"hourly_rate": "80"}})
    st = c.post("/api/answers", {"options": {"linkedin_easy_apply": True, "other": True}})
    assert st["options"] == {"linkedin_easy_apply": True}
    rate = next(f["value"] for f in st["fields"] if f["key"] == "hourly_rate")
    assert rate == "80"  # changing a switch keeps your answers
    assert (home / "helper.json").stat().st_mode & 0o777 == 0o600
    assert c.post("/api/fill", {"url": "https://x.io/a"})["linkedin_easy_apply"] is True
