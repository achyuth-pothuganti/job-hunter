"""The Chrome extension: Easy Apply steps, searches sent to Explore, and what it never does."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from test_web import board  # noqa: F401  (fixture)

EXT = Path(__file__).parent.parent / "src" / "jobhunt" / "extension"


def test_scripts_parse() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    for script in EXT.glob("*.js"):
        result = subprocess.run([node, "--check", str(script)], capture_output=True, text=True)
        assert result.returncode == 0, (script.name, result.stderr)


def test_no_logins_no_cookies_no_submit() -> None:
    manifest = json.loads((EXT / "manifest.json").read_text())
    assert set(manifest["permissions"]) == {"activeTab", "scripting"}
    hosts = manifest["host_permissions"]
    assert {"*://*.linkedin.com/*", "*://*.indeed.com/*", "*://*.dice.com/*"} <= set(hosts)
    code = "\n".join(p.read_text() for p in EXT.glob("*.js"))
    for forbidden in ("document.cookie", "chrome.cookies", "localStorage", "sessionStorage",
                      ".submit(", "requestSubmit", "chrome.storage"):  # fmt: skip
        assert forbidden not in code, forbidden
    # The only thing it clicks is a Yes/No answer; never Next, Review or Submit.
    assert re.findall(r"(\w+)\.click\(\)", code) == ["choice"]
    fill = (EXT / "fill.js").read_text()
    assert "LinkedIn Easy Apply" in fill and "Dice Easy Apply" in fill
    assert 'type: "explore"' in fill
    assert 'msg.type === "explore"' in (EXT / "background.js").read_text()


def test_send_a_search_to_explore(board: Any) -> None:  # noqa: F811
    b, c, _ = board
    items = [
        {"url": "https://www.linkedin.com/jobs/view/python-developer-at-acme-4012345678/?refId=x",
         "title": "Python Developer", "company": "Acme", "location": "United States (Remote)",
         "card": "Python Developer Acme United States (Remote) $70/hr - $80/hr Contract"},
        {"url": "https://www.linkedin.com/jobs/view/4012345679/", "title": "Senior Go Engineer",
         "company": "Beta", "location": "Remote"},
        {"url": "https://example.com/not-a-job", "title": "Ad"},
        {"url": "https://www.linkedin.com/jobs/view/4012345680/", "title": ""},
    ]  # fmt: skip
    r = c.post("/api/explore/import", {"site": "LinkedIn", "query": "python", "items": items})
    assert r == {"sent": 2, "new": 2, "known": 0, "hidden": 1}  # "senior" is in your rules
    sent = {x["title"]: x for x in b.listings.rows() if x["source"] == "sent"}
    assert "senior" in sent.pop("Senior Go Engineer")["excluded"]  # kept, flagged
    [row] = sent.values()
    assert row["url"] == "https://www.linkedin.com/jobs/view/4012345678"
    assert row["remote"] and row["contract"] and row["salary"].startswith("$70")
    assert row["search"] == "LinkedIn search: python"
    again = c.post("/api/explore/import", {"site": "LinkedIn", "items": items[:1]})
    assert again["new"] == 0 and again["known"] == 1

    indeed = [{"url": "https://www.indeed.com/viewjob?jk=0123456789abcdef&from=serp",
               "title": "Django Developer", "company": "Gamma", "location": "Austin, TX",
               "salary": "$60 an hour", "card": "Full-time"}]  # fmt: skip
    assert c.post("/api/explore/import", {"site": "Indeed", "items": indeed})["new"] == 1
    explore = c.get("/api/explore")
    assert "sent" in explore["sources"]
    gamma = next(x for x in explore["listings"] if x["company"] == "Gamma")
    assert gamma["url"] == "https://www.indeed.com/viewjob?jk=0123456789abcdef"
    assert not gamma["contract"] and gamma["salary"] == "$60 an hour"

    c.post("/api/explore/import", {"site": "Monster", "items": items}, 400)
    c.post("/api/explore/import", {"site": "Dice", "items": []}, 400)
    c.post("/api/explore/import", {"site": "Dice", "items": items[2:3]}, 400)
