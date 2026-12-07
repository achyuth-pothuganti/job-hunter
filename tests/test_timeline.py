"""Timelines, keyword-list lines and length in tailored resumes."""

from __future__ import annotations

import copy
from typing import Any

from jobhunt import ats
from jobhunt.resume import length_rule, merge, to_text
from jobhunt.timeline import check_master, end_year, too_new


def test_end_year() -> None:
    assert end_year("Jan 2016 - Jun 2018") == 2018
    assert end_year("Apr 2022–Feb2025") == 2025  # noqa: RUF001  (real resumes use en dashes)
    assert end_year("Mar 2025 – Till Date") >= 2025  # noqa: RUF001
    assert end_year("Summer") is None


def test_too_new() -> None:
    assert too_new("Built LangGraph agents and a FastAPI service", 2019) == [("LangGraph", 2024)]
    assert too_new("Used Claude Code daily", 2024) == [("Claude Code", 2025)]  # not "Claude" too
    assert too_new("Built LangGraph agents", 2024) == []
    assert too_new("Python and Django", 2010) == []


def test_master_check(master: dict[str, Any]) -> None:
    assert check_master(master) == []
    master["experience"][1]["bullets"].append("Prototyped RAG search with LangChain")  # fine
    assert check_master(master) == []
    master["experience"][1]["bullets"].append("Built LangGraph agents")  # 2024
    [problem] = check_master(master)
    assert "Beta Corp (Summer 2022) mentions LangGraph, which came out in 2024" in problem


def answer(bullets0: list[str], bullets1: list[str]) -> dict[str, Any]:
    return {
        "summary": "Backend engineer who builds Python APIs.",
        "experience": [{"source": 0, "bullets": bullets0}, {"source": 1, "bullets": bullets1}],
        "projects": [],
        "skills": [{"category": "Backend", "items": ["Python", "Flask"]}],
        "changes": "",
    }


def test_bullets_keep_to_their_own_job(master: dict[str, Any]) -> None:
    master = copy.deepcopy(master)
    master["experience"][0]["bullets"].append("Ran services on Kubernetes")
    master["skills"].append({"category": "Leadership", "items": ["Mentoring"]})
    master["skills"].append({"category": "Other", "items": ["Application Modernization"]})
    master["experience"][1]["dates"] = "Summer 2014"
    result = merge(
        master,
        answer(
            ["Built REST APIs in Python and Flask for 40 teams", "Ran services on Kubernetes",
             "Environment: Python, Flask, PostgreSQL, Kubernetes"],
            ["Fixed bugs in a Django admin on Kubernetes",  # moved from the other job
             "Fixed bugs in a Django admin while mentoring",  # soft skill: fine
             "Fixed Django admin bugs during an application modernization"],
        ),
    )  # fmt: skip
    jobs = result.resume["experience"]
    assert jobs[0]["bullets"] == [
        "Built REST APIs in Python and Flask for 40 teams",
        "Ran services on Kubernetes",
    ]
    assert jobs[1]["bullets"] == [
        "Fixed bugs in a Django admin while mentoring",
        "Fixed Django admin bugs during an application modernization",  # a practice: fine
    ]
    text = " ".join(result.warnings)
    assert "a keyword list line" in text and "doesn't show Kubernetes in this job" in text


def test_technology_newer_than_the_job(master: dict[str, Any]) -> None:
    master = copy.deepcopy(master)
    master["experience"][1]["dates"] = "Summer 2017"
    master["experience"][1]["bullets"].append("Fixed bugs in a FastAPI admin")  # master's own
    result = merge(master, answer(["Wrote SQL reports in PostgreSQL"],
                                  ["Fixed bugs in a FastAPI admin"]))  # fmt: skip
    beta = result.resume["experience"][1]
    assert beta["bullets"] == ["Fixed bugs in a Django admin"]  # the master's, minus FastAPI
    assert any("FastAPI came out in 2018" in w for w in result.warnings)


def test_length(master: dict[str, Any]) -> None:
    master = copy.deepcopy(master)
    long_bullet = "Built and ran Python Flask services for internal teams " * 4
    master["experience"][0]["bullets"] = [f"{long_bullet} {n}" for n in range(30)]
    master["experience"][1]["bullets"] = [f"Fixed Django admin bugs {n}" for n in range(12)]
    picks = answer(master["experience"][0]["bullets"], master["experience"][1]["bullets"])
    two = merge(master, picks, pages=2)
    five = merge(master, picks, pages=5)
    assert len(two.resume["experience"][0]["bullets"]) == 6  # 2 pages: at most 6 per job
    assert len(five.resume["experience"][0]["bullets"]) == 12
    assert len(to_text(two.resume).split()) <= 2 * 500
    assert "5 pages" in length_rule(5) and "up to 12" in length_rule(5)
    report = ats.check(five.resume, ["Python"], pages=1)
    assert any("at most 1 pages" in i for i in report.issues)
