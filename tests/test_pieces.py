from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from conftest import DESCRIPTION, FakeAsk, scrape_rows
from docx import Document

from jobhunt import ats, config, resume, scoring
from jobhunt.db import Job, JobStore, normalize_url
from jobhunt.llm import ClaudeCLI, LLMError
from jobhunt.search import find_jobs, format_salary

# --- config ------------------------------------------------------------------------------


def test_init_and_load(home: Path) -> None:
    cfg = config.load(home)
    assert cfg.search_terms and cfg.sheet_path == home / "Job Tracker.xlsx"
    assert (home / "config.yaml").stat().st_mode & 0o777 and (home.stat().st_mode & 0o077) == 0


def test_load_rejects_unknown_keys(home: Path) -> None:
    (home / "config.yaml").write_text("search_terms: [x]\nserch: typo\n")
    with pytest.raises(config.ConfigError, match="serch"):
        config.load(home)


def test_load_requires_search_terms(home: Path) -> None:
    (home / "config.yaml").write_text("search_terms: []\n")
    with pytest.raises(config.ConfigError):
        config.load(home)


# --- search ------------------------------------------------------------------------------


def test_format_salary() -> None:
    assert format_salary({"min_amount": 90000, "max_amount": 120000, "interval": "yearly"}) == (
        "$90,000-$120,000 yearly",
        90000.0,
    )
    assert format_salary({"min_amount": 30, "interval": "hourly"})[1] == 62400
    assert format_salary({"min_amount": float("nan")}) == (None, None)


def test_find_jobs_filters(home: Path) -> None:
    cfg = config.load(home)
    cfg.search_terms, cfg.locations, cfg.min_salary = ["python"], ["Austin"], 60000
    report = find_jobs(cfg, scrape=scrape_rows)
    assert report.found == 4
    assert [j.title for j in report.kept] == ["Backend Engineer"]
    assert report.dropped == {
        "title has 'senior'": 1,
        "no description": 1,
        "pay below minimum": 1,
    }
    assert report.kept[0].url_direct is None  # NaN cleaned


def test_find_jobs_survives_a_failing_site(home: Path) -> None:
    def boom(**_: Any) -> None:
        raise RuntimeError("429 Too Many Requests")

    report = find_jobs(config.load(home), scrape=boom)
    assert report.errors and "429" in report.errors[0]


# --- store -------------------------------------------------------------------------------


def test_store_dedupes(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "j.db")
    assert store.add(Job(url="https://x.com/a?utm=1", title="Dev", company="Acme")) == 1
    assert store.add(Job(url="https://x.com/a", title="Other", company="B")) is None  # same URL
    assert store.add(Job(url="https://y.com/b", title="DEV!", company="acme")) is None  # same job
    store.update(1, keywords=["Python"], status="scored")
    job = store.get(1)
    assert job is not None and job.keywords == ["Python"] and job.status == "scored"
    with pytest.raises(ValueError):
        store.update(1, status="bogus")


def test_normalize_url_keeps_indeed_id() -> None:
    assert (
        normalize_url("https://www.indeed.com/viewjob?jk=1")
        == "https://www.indeed.com/viewjob?jk=1"
    )
    assert (
        normalize_url("https://LinkedIn.com/jobs/view/2/?trk=x")
        == "https://linkedin.com/jobs/view/2"
    )


# --- scoring -----------------------------------------------------------------------------


def test_score_keeps_only_contacts_from_the_posting(ask: FakeAsk, master: dict[str, Any]) -> None:
    job = Job(url="u", title="Backend Engineer", company="Acme", description=DESCRIPTION)
    s = scoring.score_job(ask, job, master, "entry level")
    assert s.fit == 82 and s.verdict == "apply"
    assert s.missing == ["Kubernetes"]
    assert (s.recruiter_name, s.recruiter_email, s.recruiter_phone) == (
        "Jane Doe",
        "jane.doe@acme.io",
        "(512) 555-0142",
    )

    ask.score.update(
        recruiter_name="Made Up", recruiter_email="hr@guess.com", recruiter_phone="999-999-9999"
    )
    s = scoring.score_job(ask, job, master, "")
    assert s.recruiter_name is None
    assert s.recruiter_email == "jane.doe@acme.io"  # fell back to the posting, not the guess
    assert s.recruiter_phone == "(512) 555-0142"


def test_contacts_skip_non_recruiter_addresses() -> None:
    emails, phones = scoring.contacts_in("Write to noreply@x.com or accommodation@x.com. 2024")
    assert emails == [] and phones == []


# --- resume ------------------------------------------------------------------------------


def test_merge_enforces_facts(ask: FakeAsk, master: dict[str, Any]) -> None:
    answer = ask.tailor | {
        "summary": "Engineer with 5 years of Kubernetes.",
        "skills": [{"category": "Cloud", "items": ["Kubernetes", "Python"]}],
        "experience": [
            {"source": 0, "bullets": ["Built APIs for 400 teams"]},
            {"source": 9, "bullets": ["invented job"]},
        ],
    }
    t = resume.merge(master, answer, ["Python", "Kubernetes"])
    exp = t.resume["experience"]
    assert [e["org"] for e in exp] == ["Acme", "Beta Corp"]  # every job kept, none invented
    assert exp[1]["bullets"] == ["Fixed bugs in a Django admin"]  # untouched entry kept as is
    assert t.resume["skills"] == [{"category": "Cloud", "items": ["Python"]}]
    joined = " ".join(t.warnings)
    assert "Removed skills not in your resume: Kubernetes" in joined
    assert "400" in joined and "5" in joined
    assert "Check 'Kubernetes'" in joined
    assert t.resume["email"] == master["email"]


def test_merge_keeps_master_when_answer_is_empty(master: dict[str, Any]) -> None:
    t = resume.merge(master, {"summary": "", "experience": [], "projects": [], "skills": []})
    assert t.resume == master and t.warnings == []


def test_contains_term() -> None:
    assert resume.contains_term("Uses Node.js and C++ daily", "node.js")
    assert resume.contains_term("Uses Node.js and C++ daily", "C++")
    assert not resume.contains_term("JavaScript", "Java")


def test_render_docx_and_read_back(master: dict[str, Any], tmp_path: Path) -> None:
    path = resume.render_docx(master, tmp_path / "r.docx")
    text = "\n".join(p.text for p in Document(str(path)).paragraphs)
    for expected in ("Sam Rivera", "EXPERIENCE", "Acme", "Built REST APIs", "SKILLS", "Python"):
        assert expected in text
    assert resume.read_text(path).startswith("Sam Rivera")


def test_read_text_rejects_empty(tmp_path: Path) -> None:
    (tmp_path / "x.txt").write_text("hi")
    with pytest.raises(ValueError, match="almost no text"):
        resume.read_text(tmp_path / "x.txt")
    with pytest.raises(ValueError, match="Can't read"):
        resume.read_text(tmp_path / "x.pages")


def test_check_import_flags_new_numbers(master: dict[str, Any]) -> None:
    source = resume.to_text(master).replace("35%", "30%")
    assert resume.check_import(source, master) == ["Number not in your original resume: 35"]


def test_safe_filename() -> None:
    assert resume.safe_filename("7", "Acme, Inc.", "Sr. Dev / API") == "7-Acme-Inc-Sr-Dev-API"


# --- ATS ---------------------------------------------------------------------------------


def test_ats_check(master: dict[str, Any]) -> None:
    report = ats.check(master, ["Python", "Flask", "Kubernetes", "PostgreSQL"])
    assert report.matched == ["Python", "Flask", "PostgreSQL"] and report.missing == ["Kubernetes"]
    assert "short" in " ".join(report.issues)  # the fixture resume is tiny
    assert report.score == 75 - 5
    master["email"] = ""
    assert "no email address" in ats.check(master, []).issues


# --- claude CLI wrapper ------------------------------------------------------------------


def test_cli_command_has_no_tools() -> None:
    cmd = ClaudeCLI(model="haiku").command({"type": "object"})
    assert cmd[cmd.index("--tools") + 1] == ""
    assert "--restricted" in cmd and "--strict-mcp-config" in cmd
    assert "--no-session-persistence" in cmd


def test_cli_parse() -> None:
    llm = ClaudeCLI()
    out = llm.parse(
        '{"type":"result","subtype":"success","structured_output":{"a":1},"total_cost_usd":0.02}'
    )
    assert out == {"a": 1} and llm.total_cost_usd == pytest.approx(0.02)
    assert llm.parse('{"subtype":"success","result":"{\\"a\\": 2}"}') == {"a": 2}
    with pytest.raises(LLMError, match="no answer"):
        llm.parse("", "Not logged in", 1)
    with pytest.raises(LLMError, match="stopped"):
        llm.parse('{"subtype":"error_max_turns","is_error":true}')
    with pytest.raises(LLMError, match="format"):
        llm.parse('{"subtype":"success","result":"plain words"}')


def test_cli_runs_a_fake_claude(tmp_path: Path) -> None:
    fake = tmp_path / "claude"
    fake.write_text(
        "#!/bin/sh\ncat >/dev/null\n"
        'echo \'{"subtype":"success","structured_output":{"ok":true}}\'\n'
    )
    fake.chmod(0o755)
    assert ClaudeCLI(claude_bin=str(fake))("hi", {"type": "object"}) == {"ok": True}
    with pytest.raises(LLMError, match="isn't installed"):
        ClaudeCLI(claude_bin=str(tmp_path / "missing"))("hi", {})


# --- added: weighting, synonyms, migration, blocked sites ---------------------------------


def test_ats_weights_required_over_preferred(master: dict[str, Any]) -> None:
    master["summary"] += " " + "filler " * 300  # long enough: no 'short' penalty
    all_req = ats.check(master, ["Python", "Flask"], ["Docker", "Kubernetes"])
    assert all_req.score == 75  # every required, no preferred
    all_pref = ats.check(master, ["Docker", "Kubernetes"], ["Python", "Flask"])
    assert all_pref.score == 25
    assert ats.check(master, [], ["Python"]).score == 100
    assert ats.check(master, [], []).score == 100


def test_contains_term_synonyms_and_plurals() -> None:
    assert resume.contains_term("BS Computer Science", "Bachelor's degree")
    assert resume.contains_term("did code review", "Code reviews")
    assert resume.contains_term("ran k8s clusters", "Kubernetes")
    assert resume.contains_term("Postgres", "PostgreSQL")
    assert not resume.contains_term("Master the craft", "Bachelor's degree")
    assert not resume.contains_term("", "Python") and not resume.contains_term("x", "")


def test_store_migrates_old_database(tmp_path: Path) -> None:
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE jobs (id INTEGER PRIMARY KEY, found TEXT NOT NULL, site TEXT, "
        "url TEXT NOT NULL UNIQUE, url_direct TEXT, title TEXT NOT NULL, company TEXT, "
        "location TEXT, remote INTEGER, salary TEXT, date_posted TEXT, description TEXT, "
        "search TEXT, dedupe_key TEXT, fit INTEGER, verdict TEXT, reasons TEXT, "
        "keywords TEXT NOT NULL DEFAULT '[]', missing TEXT NOT NULL DEFAULT '[]', "
        "watch_out TEXT, recruiter_name TEXT, recruiter_email TEXT, recruiter_phone TEXT, "
        "resume_path TEXT, ats INTEGER, ats_notes TEXT, status TEXT NOT NULL DEFAULT 'new', "
        "applied TEXT, notes TEXT, updated TEXT NOT NULL)"
    )
    conn.commit()
    conn.close()
    store = JobStore(path)
    store.add(Job(url="https://a", title="Dev"))
    store.update(1, preferred=["Docker"])
    job = store.get(1)
    assert job is not None and job.preferred == ["Docker"]


def test_blocked_site_messages_reach_the_report(home: Path) -> None:
    import logging

    def blocked(**_: Any) -> list[Any]:
        logging.getLogger("jobspy.linkedin").error("response status code 429 (blocked)")
        return []

    report = find_jobs(config.load(home), scrape=blocked)
    assert any("(linkedin): response status code 429" in e for e in report.errors)


def test_score_splits_required_and_preferred(ask: FakeAsk, master: dict[str, Any]) -> None:
    ask.score["preferred"] = ["Docker", "Python"]  # duplicate of a required one is dropped
    job = Job(url="u", title="Backend Engineer", company="Acme", description=DESCRIPTION)
    s = scoring.score_job(ask, job, master, "")
    assert s.preferred == ["Docker"]
    assert s.missing == ["Kubernetes", "Docker"]


def test_merge_allows_skills_mentioned_outside_the_skills_list(master: dict[str, Any]) -> None:
    master["summary"] += " Also built services with FastAPI."
    answer = {
        "summary": "",
        "experience": [],
        "projects": [],
        "skills": [{"category": "Backend", "items": ["FastAPI", "Python", "Rust"]}],
    }
    t = resume.merge(master, answer)
    assert t.resume["skills"] == [{"category": "Backend", "items": ["FastAPI", "Python"]}]
    assert t.warnings == ["Removed skills not in your resume: Rust"]


# --- contract / remote filters -----------------------------------------------------------


def _job(**kw: Any) -> Job:
    base: dict[str, Any] = {
        "url": "u",
        "title": "Python Developer",
        "location": "Austin, TX",
        "description": "Build APIs.",
    }
    return Job(**(base | kw))


def test_is_remote_is_strict() -> None:
    from jobhunt.search import is_remote

    assert is_remote(_job(remote=True))
    assert is_remote(_job(location="Remote, US"))
    assert is_remote(_job(description="This is a fully remote position."))
    assert not is_remote(_job(remote=True, title="Python Developer (Hybrid)"))
    assert not is_remote(_job(description="Remote work possible, hybrid 2 days on-site."))
    assert not is_remote(_job())


def test_has_job_type_contract() -> None:
    from jobhunt.search import has_job_type

    assert has_job_type(_job(job_type="contract"), "contract")
    assert has_job_type(_job(job_type="fulltime, contract"), "contract")
    assert has_job_type(_job(title="Python Developer - C2C"), "contract")
    assert has_job_type(_job(description="12 month contract, W2 or 1099."), "contract")
    assert not has_job_type(_job(job_type="fulltime"), "contract")  # label wins over text
    assert not has_job_type(_job(job_type="fulltime", description="contract"), "contract")
    assert not has_job_type(_job(), "contract")
    assert has_job_type(_job(job_type="fulltime"), "fulltime")


def test_find_jobs_contract_remote_only(home: Path) -> None:
    cfg = config.load(home)
    cfg.search_terms, cfg.locations = ["python"], ["US"]
    cfg.exclude_title_words, cfg.remote_only, cfg.job_type = [], True, "contract"
    seen: dict[str, Any] = {}

    def scrape(**kw: Any) -> list[dict[str, Any]]:
        seen.update(kw)
        base = {"site": "linkedin", "company": "A", "description": "Python work."}
        return [
            {
                **base,
                "job_url": "https://a/1",
                "title": "Python Dev",
                "job_type": "contract",
                "is_remote": True,
            },
            {
                **base,
                "job_url": "https://a/2",
                "title": "Python Dev 2",
                "job_type": "fulltime",
                "is_remote": True,
            },
            {
                **base,
                "job_url": "https://a/3",
                "title": "Python Dev 3",
                "job_type": "contract",
                "is_remote": False,
                "location": "Dallas, TX",
            },
        ]

    report = find_jobs(cfg, scrape=scrape)
    assert seen["job_type"] == "contract" and seen["is_remote"] is True
    assert [j.title for j in report.kept] == ["Python Dev"]
    assert report.kept[0].job_type == "contract"
    assert report.dropped == {"not contract": 1, "not remote": 1}


def test_config_rejects_unknown_job_type(home: Path) -> None:
    (home / "config.yaml").write_text("search_terms: [x]\njob_type: gig\n")
    with pytest.raises(config.ConfigError, match="job_type"):
        config.load(home)
    (home / "config.yaml").write_text("search_terms: [x]\njob_type: Full-Time\n")
    assert config.load(home).job_type == "fulltime"


def test_merge_keeps_original_when_a_skill_item_is_padded(master: dict[str, Any]) -> None:
    master["skills"].append({"category": "Cloud", "items": ["AWS (EC2, S3, Lambda)"]})
    answer = {
        "summary": "",
        "experience": [],
        "projects": [],
        "skills": [{"category": "Cloud", "items": ["AWS (EC2, S3, Lambda, Step Functions)"]}],
    }
    t = resume.merge(master, answer)
    assert t.resume["skills"] == [{"category": "Cloud", "items": ["AWS (EC2, S3, Lambda)"]}]
    assert "kept your original: AWS (EC2, S3, Lambda)" in t.warnings[0]


def test_required_only_score(master: dict[str, Any]) -> None:
    master["summary"] += " " + "filler " * 300
    report = ats.check(master, ["Python", "Flask"], ["Docker", "Kubernetes"])
    assert report.score == 75 and report.required_score == 100
    report = ats.check(master, ["Python", "Rust"], [])
    assert report.required_score == 50 and report.score == 50
    assert ats.check(master, [], ["Docker"]).required_score == 100


def test_apply_on_must_be_known(home: Path) -> None:
    (home / "config.yaml").write_text("search_terms: [x]\napply_on: some\n")
    with pytest.raises(config.ConfigError, match="apply_on"):
        config.load(home)


def test_general_terms_met_by_specific_tools() -> None:
    from jobhunt.resume import contains_term

    assert contains_term("Provisioned AWS with Terraform", "infrastructure as code")
    assert contains_term("Built Docker images", "Containerization")
    assert contains_term("containerized services", "containerization")
    assert not contains_term("Infrastructure as code reviews", "Terraform")  # not the reverse
    assert not contains_term("Used containers", "Docker")


def test_mixed_date_styles_are_a_tip_not_a_penalty(master: dict[str, Any]) -> None:
    # The sample resume has "Jan 2023 - Present" and "Summer 2022".
    report = ats.check(master, ["Python", "Flask"])
    assert ats.date_styles(master) == ["month_name", "year"]
    assert report.tips and "Jan 2023, 2023" in report.tips[0]
    assert report.tips[0] in report.notes()
    master["experience"][1]["dates"] = "Jun 2022 - Aug 2022"
    same = ats.check(master, ["Python", "Flask"])
    assert same.tips == [] and same.score == report.score  # nothing taken off either way
