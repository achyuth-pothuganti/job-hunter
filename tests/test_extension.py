"""The Chrome extension: Easy Apply steps, searches sent to Explore, and what it never does."""

from __future__ import annotations

import functools
import html
import http.server
import json
import os
import re
import shutil
import subprocess
import threading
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
    # The only things it clicks are a Yes/No answer and, on Workday, a dropdown and one of
    # its options (through safeClick, which refuses anything else); never Next or Submit.
    assert sorted(re.findall(r"(\w+)\.click\(\)", code)) == ["choice", "el"]
    workday = (EXT / "workday.js").read_text()
    assert workday.count(".click()") == 1 and "if (!W.safeToClick(el)) return false;" in workday
    assert '"workday.js", "posts.js", "fill.js"' in (EXT / "background.js").read_text()
    assert "*://*.myworkdaysite.com/*" in hosts
    fill = (EXT / "fill.js").read_text()
    assert "LinkedIn Easy Apply" in fill and "Dice Easy Apply" in fill
    # On LinkedIn it stops before filling anything unless you turned that on.
    stop = fill.index("!data.linkedin_easy_apply")
    assert stop < fill.index("fillForm(data, root, flow)") and "linkedin\\.com" in fill
    assert 'type: "explore"' in fill
    assert 'msg.type === "explore"' in (EXT / "background.js").read_text()
    # Saving a post reads the post you clicked; that click is stopped before LinkedIn sees it.
    assert 'type: "post"' in fill and 'msg.type === "post"' in (EXT / "background.js").read_text()
    assert "e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation();" in fill
    posts_js = (EXT / "posts.js").read_text()
    assert "addEventListener" not in posts_js and "fetch(" not in posts_js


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
    [gamma] = c.post("/api/explore/search", {"company": "gamma"})["items"]
    assert gamma["url"] == "https://www.indeed.com/viewjob?jk=0123456789abcdef"
    assert not gamma["contract"] and gamma["salary"] == "$60 an hour"

    c.post("/api/explore/import", {"site": "Monster", "items": items}, 400)
    c.post("/api/explore/import", {"site": "Dice", "items": []}, 400)
    c.post("/api/explore/import", {"site": "Dice", "items": items[2:3]}, 400)


WORKDAY_CHECKS = r"""
const vm = require("vm");
const fs = require("fs");
const ctx = { window: {} };
vm.runInNewContext(fs.readFileSync(process.argv.at(-1), "utf8"), ctx);
const W = ctx.window.JobHuntWorkday;
const out = {};
out.host = ["acme.wd5.myworkdayjobs.com", "wd1.myworkdaysite.com", "myworkdayjobs.com.evil.io",
            "example.com"].map(W.isWorkday);
out.kinds = ["My Information", "My Experience", "Application Questions",
             "Voluntary Disclosures", "Self Identify", "Review", "Something Else",
             "current step 2 of 6 My Experience"].map(W.stepKind);
out.eeo = [W.looksLikeEEO("Voluntary Self-Identification of Disability Form CC-305"),
           W.looksLikeEEO("Tell us about your work history")];
out.spell = [W.spell("state", "ga"), W.spell("state", "Georgia"), W.spell("country", "USA"),
             W.spell("city", "GA")];
const sponsor = ["Yes", "No, I will not require sponsorship"];
out.pick = [
  W.matchOption(["Yes", "No"], "No"),
  W.matchOption(sponsor, "No"),
  W.matchOption(["Not applicable", "No"], "No"),
  W.matchOption(["Not applicable", "Yes"], "No"),
  W.matchOption(["Alabama", "Georgia"], "Georgia"),
  W.matchOption(["Canada", "United States of America (+1)"], "United States of America"),
  W.matchOption(["Yes", "No"], ""),
];
const fake = (tag, attrs, text) => ({ tagName: tag, textContent: text || "",
  getAttribute: (k) => (k in attrs ? attrs[k] : null) });
out.click = [
  fake("button", { "aria-haspopup": "listbox", id: "address--countryRegion" }, "Select One"),
  fake("div", { role: "option" }, "Georgia"),
  fake("button", { "data-automation-id": "bottom-navigation-next-button" }, "Save and Continue"),
  fake("button", { "data-automation-id": "pageFooterNextButton" }, "Next"),
  fake("button", {}, "Submit"),
  fake("button", { "aria-haspopup": "listbox",
                   "data-automation-id": "bottom-navigation-submit" }, "x"),
  fake("a", { role: "link" }, "Sign In"),
  null,
].map(W.safeToClick);
console.log(JSON.stringify(out));
"""


def test_workday_rules() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    run = subprocess.run(
        [node, "-e", WORKDAY_CHECKS, "--", str(EXT / "workday.js")],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert run.returncode == 0, run.stderr
    out = json.loads(run.stdout)
    assert out["host"] == [True, True, False, False]
    assert out["kinds"] == ["info", "experience", "questions", "eeo", "eeo", "review", "other",
                            "experience"]  # fmt: skip
    assert out["eeo"] == [True, False]
    assert out["spell"] == ["Georgia", "Georgia", "United States of America", "GA"]
    assert out["pick"] == [1, 1, 1, -1, 1, 1, -1]  # "No" never picks "Not applicable"
    assert out["click"] == [True, True, False, False, False, False, False, False]


CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


@pytest.mark.skipif(
    not os.environ.get("JOBHUNT_BROWSER_TESTS") or not Path(CHROME).exists(),
    reason="set JOBHUNT_BROWSER_TESTS=1 (needs Google Chrome) to run the browser test",
)
def test_workday_steps_in_chrome(tmp_path: Path) -> None:
    """The whole Workday flow in headless Chrome, on this Mac only: a made-up page served
    from 127.0.0.1 under a Workday-like name. Each step is filled as it appears, demographic
    steps and Review are left alone, and nothing clicks Next."""
    result = _in_chrome(tmp_path, "workday_flow.html", "acme.wd5.myworkdayjobs.com",
                        ["workday.js", "fill.js"])  # fmt: skip
    _check_workday(result)


@pytest.mark.skipif(
    not os.environ.get("JOBHUNT_BROWSER_TESTS") or not Path(CHROME).exists(),
    reason="set JOBHUNT_BROWSER_TESTS=1 (needs Google Chrome) to run the browser test",
)
def test_save_a_post_in_chrome(tmp_path: Path) -> None:
    """Save a post on a made-up feed served under LinkedIn's name from 127.0.0.1: the
    helper asks you to pick, reads only the post you clicked, and the click never reaches
    the page (no link opened, nothing liked); after that, clicks are the page's again."""
    out = _in_chrome(tmp_path, "linkedin_feed.html", "www.linkedin.com",
                     ["posts.js", "fill.js"])  # fmt: skip
    assert "Click the post you want to save" in out["panel"] and "dashed" in out["lit"]
    [msg] = out["sent"]
    post = msg["payload"]
    assert msg["type"] == "post"
    assert post["url"].endswith("/feed/update/urn:li:activity:7000000000000000001/")
    assert post["author"] == "Pat Example" and post["posted"] == "2d"
    assert post["headline"] == "Technical Recruiter at Acme Robotics"
    assert post["author_url"] == "https://www.linkedin.com/in/pat-example"
    assert "Backend Engineer (Python)" in post["text"]
    assert "started a new position" not in post["text"]  # only the post you picked
    assert post["links"] == ["https://boards.greenhouse.io/acme/jobs/123"] and post["cut"] is True
    assert "Saved: Pat Example's post (Backend Engineer at Acme Robotics)" in out["after"]
    assert "may be cut short" in out["after"]
    # The picking click never reached the page; the next one did (text, then its post).
    assert out["log"] == ["SITE GOT CLICK t1", "SITE GOT CLICK p1"], out["log"]
    assert out["href"].endswith("/page.html")  # the Apply link was not followed


def _in_chrome(tmp_path: Path, fixture: str, host: str, scripts: list[str]) -> Any:
    """Serve a made-up page from 127.0.0.1 under `host`, run it in headless Chrome and return
    what it wrote in <pre id=result>."""
    for name in scripts:
        shutil.copy(EXT / name, tmp_path / name)
    shutil.copy(Path(__file__).parent / "fixtures" / fixture, tmp_path / "page.html")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path))
    handler.log_message = lambda *_a: None  # type: ignore[method-assign]
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        out = subprocess.run(
            [CHROME, "--headless=new", "--disable-gpu", "--no-first-run",
             f"--user-data-dir={tmp_path / 'profile'}",
             "--disable-features=HttpsUpgrades,HttpsFirstBalancedModeAutoEnable",
             f"--host-resolver-rules=MAP {host} 127.0.0.1:{server.server_address[1]}",
             "--virtual-time-budget=30000", "--dump-dom", f"http://{host}:80/page.html"],
            capture_output=True, text=True, timeout=120, check=False,
        )  # fmt: skip
    finally:
        server.shutdown()
    found = re.search(r'<pre id="result">(.*?)</pre>', out.stdout, re.S)
    assert found and found.group(1).strip(), out.stderr[-2000:]
    return json.loads(html.unescape(found.group(1)))


def _check_workday(result: Any) -> None:
    steps = {
        title: {f["id"]: (f["value"], f["outline"]) for f in fields if "id" in f}
        for title, fields in result["snap"].items()
    }
    panel = {t: next(f["panel"] for f in fs if "panel" in f) for t, fs in result["snap"].items()}
    info = steps["My Information"]
    assert info["name--legalName--firstName"] == ("Sam", "blue")
    assert info["address--countryRegion"] == ("Georgia", "blue")  # "GA" in your answers
    assert info["phoneNumber--phoneNumber"] == ("404-555-0100", "blue")
    assert info["phoneNumber--extension"] == ("", "")  # never the phone number
    assert info["phoneNumber--phoneType"] == ("Select One", "orange")  # no answer: yours
    assert steps["My Experience"]["file-upload-input-ref"] == ("Sam Rivera Resume.docx", "blue")
    questions = steps["Application Questions"]
    assert questions["q1"][0] == "Yes" and questions["q2"][0].startswith("No, I will not")
    assert questions["q3"] == ("75", "blue") and questions["q4"] == ("Select One", "orange")
    for title in ("Voluntary Disclosures", "Section 5", "Review"):  # left alone
        assert all(value in ("", "Select One") for value, _ in steps[title].values()), title
    assert "Left to you on purpose" in panel["Section 5"]  # the disability form, any title
    assert "click Submit yourself" in panel["Review"]
    assert not any("NEXT" in line or "ERROR" in line for line in result["log"]), result["log"]
