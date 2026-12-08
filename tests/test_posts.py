"""Hiring posts you saved: reading them by rules, storing them, and the board's Posts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from conftest import DESCRIPTION
from test_contacts import EXPORT
from test_web import board  # noqa: F401  (fixture)

from jobhunt import posts

# Made-up posts, written the way hiring posts usually are.
RECRUITER = """We're hiring! 🚀
Acme Robotics is hiring two Software Engineers and a Data Analyst Intern (Summer 2027).

📍 Austin, TX (hybrid)
✅ Backend Engineer (Python)
✅ Data Analyst Intern

Unfortunately we are unable to sponsor visas for these roles.
Apply: https://boards.greenhouse.io/acme/jobs/123?utm_source=li or email jobs@acme.io
#hiring https://www.linkedin.com/feed/hashtag/hiring
"""
MANAGER = "My team at Palantir needs a frontend developer! Remote US, contract to hire. DM me."


def test_reading_a_post() -> None:
    r = posts.read(RECRUITER, "Technical Recruiter at Acme Robotics | Hiring")
    assert r["company"] == "Acme Robotics"
    assert r["roles"] == ["Software Engineers", "Backend Engineer", "Data Analyst Intern"]
    assert r["places"] == ["Austin, TX"] and r["workplace"] == ["hybrid"]
    assert r["visa"] == ["no-sponsor"] and "unable to sponsor" in r["visa_note"]
    assert r["links"] == ["https://boards.greenhouse.io/acme/jobs/123?utm_source=li"]
    assert r["emails"] == ["jobs@acme.io"] and "internship" in r["kinds"]
    m = posts.read(MANAGER, "Engineering Manager @ Palantir")
    assert m["company"] == "Palantir" and m["roles"] == ["frontend developer"]
    assert m["workplace"] == ["remote"] and "c2h" in m["kinds"]
    assert posts.read("Excited to share I started a new job!")["roles"] == []
    assert posts.job_link("https://jobs.lever.co/acme/1")
    assert not posts.job_link("https://lnkd.in/x")
    assert not posts.job_link("https://forms.gle/abc")


def test_saving_posts(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no text"):
        posts.Post.from_dict({"text": "hi"})
    with pytest.raises(ValueError, match="https"):
        posts.Post.from_dict({"text": MANAGER, "url": "javascript:alert(1)"})
    s = posts.PostStore(tmp_path / "posts.db")
    assert (tmp_path / "posts.db").stat().st_mode & 0o077 == 0
    url = "https://www.linkedin.com/feed/update/urn:li:activity:1/?trk=x"
    short = posts.Post.from_dict({"url": url, "text": RECRUITER[:60], "author": "Pat Lee"})
    saved, new = s.save(short, day="2026-12-08")
    assert new and saved["author"] == "Pat Lee" and saved["status"] == "new"
    # The same post again after "…more": one post, the longer text kept.
    again, new = s.save(posts.Post.from_dict({"url": url.split("?")[0] + "/", "text": RECRUITER}))
    assert not new and again["id"] == saved["id"] and again["text"] == RECRUITER.strip()
    s.save(posts.Post.from_dict({"url": url, "text": RECRUITER[:40] + " shorter"}))
    assert s.get(saved["id"])["text"] == RECRUITER.strip()
    pasted, new = s.save(posts.Post.from_dict({"text": MANAGER}, "pasted"))
    assert new and pasted["source"] == "pasted" and pasted["url"] == ""
    assert s.save(posts.Post.from_dict({"text": f"  {MANAGER} "}, "pasted"))[1] is False
    s.mark(pasted["id"], "added", 7)
    assert s.counts() == {"new": 1, "added": 1, "done": 0} and s.get(pasted["id"])["job_id"] == 7
    with pytest.raises(ValueError):
        s.mark(pasted["id"], "deleted")
    s.remove(pasted["id"])
    assert [p["id"] for p in s.list()] == [saved["id"]]
    s.close()


def test_board_posts(board: Any) -> None:  # noqa: F811
    b, c, _ = board
    c.post("/api/contacts/import", {"text": EXPORT})  # Grace Hopper works at Palantir
    from_helper = {
        "url": "https://www.linkedin.com/feed/update/urn:li:activity:2/",
        "author": "Sam Manager", "headline": "Engineering Manager @ Palantir",
        "author_url": "https://www.linkedin.com/in/sam-example", "posted": "2d",
        "text": MANAGER, "links": [], "cut": False,
    }  # fmt: skip
    got = c.post("/api/posts", from_helper)
    assert got["new"] and got["post"]["read"]["company"] == "Palantir"
    c.post("/api/posts", {"text": "x"}, 400)
    c.post("/api/posts", {"text": DESCRIPTION, "pasted": True})
    state = c.get("/api/posts")
    assert state["counts"] == {"new": 2, "added": 0, "done": 0}
    helper = next(p for p in state["posts"] if p["source"] == "linkedin")
    assert helper["contacts_n"] == 1 and helper["contacts"][0]["name"] == "Grace Hopper"

    # Add to board: no job link in it, so the post's own text is the description.
    task = c.post(f"/api/posts/{helper['id']}/add")
    assert task["label"] == "Add a job from a post"
    b.tasks.wait()
    done = c.get("/api/state")["task"]
    assert done["state"] == "done", done["messages"]
    job = b.app.store.get(done["result"]["job_id"])
    assert "Posted by Sam Manager (Engineering Manager @ Palantir)" in (job.description or "")
    marked = next(p for p in c.get("/api/posts")["posts"] if p["id"] == helper["id"])
    assert marked["status"] == "added" and marked["job_id"] == job.id

    pasted = next(p for p in state["posts"] if p["source"] == "pasted")
    assert c.post(f"/api/posts/{pasted['id']}/mark", {"status": "done"})["counts"]["done"] == 1
    c.post(f"/api/posts/{pasted['id']}/mark", {"status": "nope"}, 400)
    assert len(c.post(f"/api/posts/{pasted['id']}/remove")["posts"]) == 1
    c.post("/api/posts/999/add", {}, 404)
