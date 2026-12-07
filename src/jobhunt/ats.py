"""An ATS-style check of a tailored resume. Plain code, no AI.

Real applicant tracking systems differ, but they mostly look for the same things: the job's
keywords in plain text, standard section headings, and contact details they can parse.
The score is the share of the job's keywords the resume contains (required ones weigh
three times as much as preferred ones), minus format problems. Tips (such as dates written
in more than one style, which parsers can misread as a gap in your experience) cost nothing.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from jobhunt.resume import contains_term, to_text


@dataclass(slots=True)
class ATSReport:
    score: int  # all keywords: required count 75%, preferred 25%
    matched: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    required_score: int = 100  # required keywords only (what apply_on: required uses)
    tips: list[str] = field(default_factory=list)  # worth a look; not taken off the score

    def notes(self) -> str:
        parts = []
        if self.missing:
            parts.append(f"Missing: {', '.join(self.missing)}")
        parts += self.issues
        parts += self.tips
        return "; ".join(parts)


_YEAR = r"(?:19|20)\d{2}"
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_DATE_STYLES = re.compile(
    rf"(?P<month_name>\b{_MONTH}\.?,?\s+{_YEAR}\b)"
    rf"|(?P<numeric>\b\d{{1,2}}[/.-]{_YEAR}\b|\b{_YEAR}[/.-]\d{{1,2}}\b)"
    rf"|(?P<year>\b{_YEAR}\b)",
    re.IGNORECASE,
)


def date_styles(resume: dict[str, Any]) -> list[str]:
    """How the dates of your jobs are written: "Jan 2023", "01/2023" or just "2023"."""
    seen: dict[str, None] = {}
    for entry in resume.get("experience") or []:
        for m in _DATE_STYLES.finditer(str(entry.get("dates") or "")):
            seen[m.lastgroup or ""] = None
    return list(seen)


def check(
    resume: dict[str, Any],
    keywords: Sequence[str],
    preferred: Sequence[str] = (),
    *,
    pages: int = 2,
) -> ATSReport:
    """Required keywords count for 75%, preferred ones for 25%, minus 5 per format issue."""
    text = to_text(resume)
    terms = [*keywords, *(p for p in preferred if p not in keywords)]
    matched = [k for k in terms if contains_term(text, k)]
    missing = [k for k in terms if k not in matched]
    issues = []
    if not resume.get("email"):
        issues.append("no email address")
    if not resume.get("phone"):
        issues.append("no phone number")
    if not resume.get("experience") and not resume.get("projects"):
        issues.append("no experience or projects section")
    if not resume.get("skills"):
        issues.append("no skills section")
    tips = []
    styles = date_styles(resume)
    if len(styles) > 1:
        shown = {"month_name": "Jan 2023", "numeric": "01/2023", "year": "2023"}
        tips.append(
            "job dates are written in more than one way ("
            + ", ".join(shown[s] for s in styles)
            + "); some ATS parsers then misread your years of experience"
        )
    words = len(text.split())
    if words < 250:
        issues.append(f"short ({words} words)")
    elif words > pages * 550:
        issues.append(f"long ({words} words); aim for at most {pages} pages")

    def share(group: Sequence[str]) -> float | None:
        return sum(k in matched for k in group) / len(group) if group else None

    req, pref = share(keywords), share([p for p in preferred if p not in keywords])
    if req is not None and pref is not None:
        coverage = 0.75 * req + 0.25 * pref
    else:
        coverage = req if req is not None else pref if pref is not None else 1.0
    penalty = 5 * len(issues)
    score = max(0, min(100, round(coverage * 100) - penalty))
    required = max(0, min(100, round((req if req is not None else 1.0) * 100) - penalty))
    return ATSReport(score, matched, missing, issues, required, tips)
