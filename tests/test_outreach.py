"""Messages to people you know: plain and Claude drafts, the log, one nudge, the board."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest
from test_contacts import EXPORT
from test_web import board  # noqa: F401  (fixture)

from jobhunt import contacts, outreach
from jobhunt.db import Job

JOB = Job(url="https://x.io/1", title="Data Analyst Intern", company="Acme Data",
          description="SQL and Python. Summer 2027.")  # fmt: skip
ADA = {"name": "Ada Byron", "position": "Staff Engineer"}


class Writer:
    def __init__(self, body: str) -> None:
        self.body = body
        self.prompts: list[str] = []

    def __call__(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        assert schema is outreach.DRAFT_SCHEMA
        self.prompts.append(prompt)
        return {"subject": "Your team at Acme", "body": self.body}


def test_plain_draft_uses_only_what_it_has() -> None:
    got = outreach.plain(JOB, ADA, how="Georgia State ACM", own="I love SQL puzzles.", me="Sam")
    body = got["body"]
    assert body.startswith("Hi Ada,") and "Georgia State ACM" in body
    assert "Data Analyst Intern role at Acme Data" in body and "I love SQL puzzles." in body
    assert "referral" not in body.lower() and body.endswith("Thanks,\nSam")
    assert "connected through" not in outreach.plain(JOB, ADA)["body"]


def test_claude_draft_keeps_your_words(master: dict[str, Any]) -> None:
    ask = Writer("Hi [NAME],\n\nI'm applying for the analyst internship.\n\nThanks,\nSam")
    got = outreach.draft(ask, JOB, ADA, master, how="", own="I tutor SQL.", me="Sam")
    assert got["body"].startswith("Hi Ada,")  # put in here: Claude never saw the name
    assert "I tutor SQL." in got["body"] and got["body"].endswith("Thanks,\nSam")
    assert got["note"] == ""
    prompt = ask.prompts[0]
    assert "Do NOT ask for a referral" in prompt and "Never invent" in prompt
    assert "SQL and Python" in prompt and "[NAME]" in prompt and "Staff Engineer" in prompt
    assert "Ada" not in prompt and "Byron" not in prompt
    long = outreach.draft(Writer("word " * 200), JOB, ADA, master)
    assert "200 words" in long["note"]
    empty = outreach.draft(Writer(""), JOB, ADA, master, me="Sam")
    assert "no draft" in empty["note"] and empty["body"].startswith("Hi Ada,")


def test_log_and_one_nudge(tmp_path: Path) -> None:
    s = contacts.ContactStore(tmp_path / "contacts.db")
    with pytest.raises(ValueError):
        s.log_sent("  ")
    a = s.log_sent("Ada Byron", "Acme Data, Inc.", job_id=7, how="classmate", day="2026-11-20")
    b = s.log_sent("Grace Hopper", "Palantir", day="2026-12-05")
    s.log_sent("Alan Turing", "AcmeData", day="2026-11-01")
    today = date(2026, 12, 8)
    due = s.nudges_due(today)
    assert [e["name"] for e in due] == ["Alan Turing", "Ada Byron"] and due[1]["days"] == 18
    s.mark(a["id"], "nudged", "2026-12-08")
    turing = due[0]["id"]
    s.mark(turing, "replied")
    assert s.nudges_due(today) == []  # one nudge, then it stops; replies end it
    assert s.nudges_due(date(2026, 12, 30))[0]["name"] == "Grace Hopper"
    s.mark(b["id"], "closed")
    assert s.nudges_due(date(2026, 12, 30)) == []
    with pytest.raises(ValueError):
        s.mark(b["id"], "deleted")
    # For a job: its own messages and anyone at the same company (by name, like matching).
    names = [e["name"] for e in s.outreach(job_id=7, company="Acme Data")]
    assert names == ["Ada Byron", "Alan Turing"]
    s.remove_entry(b["id"])
    assert len(s.outreach()) == 2
    s.forget()  # forgetting your connections keeps the log of what you sent
    assert len(s.outreach()) == 2
    s.close()


def test_board_people_drafts_and_today(board: Any) -> None:  # noqa: F811
    b, c, _ = board
    c.post("/api/contacts/import", {"text": EXPORT})
    b.app.run()
    job = b.app.store.list()[0]
    b.app.store.update(job.id, company="Palantir")
    d = c.get(f"/api/jobs/{job.id}")
    assert [p["name"] for p in d["people"]] == ["Grace Hopper"] and d["outreach"] == []
    assert d["my_name"] == "Sam Rivera"

    ask = {"name": "Grace Hopper", "how": "GSU alumni", "own": "I build APIs."}
    draft = c.post(f"/api/jobs/{job.id}/outreach/draft", ask)
    assert draft["body"].startswith("Hi Grace,") and "I build APIs." in draft["body"]
    assert draft["body"].endswith("Sam Rivera")
    c.post(f"/api/jobs/{job.id}/outreach/draft", {"name": " "}, 400)
    b.app.ask = Writer("Hi [NAME],\n\nShort note.\n\nThanks,\nSam Rivera")
    ai = c.post(f"/api/jobs/{job.id}/outreach/draft", {"name": "Grace Hopper", "ai": True})
    assert ai["body"].startswith("Hi Grace,") and ai["subject"] == "Your team at Acme"
    assert "Grace" not in b.app.ask.prompts[0] and "Hopper" not in b.app.ask.prompts[0]

    got = c.post("/api/outreach", {"name": "Grace Hopper", "company": "Palantir",
                                   "job_id": job.id, "how": "GSU alumni"})  # fmt: skip
    entry = got["entry"]
    assert entry["sent"] == date.today().isoformat() and entry["job_id"] == job.id
    assert c.get(f"/api/jobs/{job.id}")["outreach"][0]["name"] == "Grace Hopper"
    assert c.get("/api/today")["people_due"] == []  # not a week yet
    b.contacts._conn.execute("UPDATE outreach SET sent = '2026-01-01'")
    b.contacts._conn.commit()
    [due] = c.get("/api/today")["people_due"]
    assert due["name"] == "Grace Hopper" and "Hi Grace" in due["draft"]
    assert "Sam Rivera" in due["draft"]
    c.post(f"/api/outreach/{entry['id']}/mark", {"what": "nudged"})
    assert c.get("/api/today")["people_due"] == []
    c.post(f"/api/outreach/{entry['id']}/mark", {"what": "nope"}, 400)
    c.post("/api/outreach/999/mark", {"what": "replied"}, 404)
    c.post("/api/outreach", {"name": ""}, 400)
    assert c.post(f"/api/outreach/{entry['id']}/remove", {})["log"] == []
