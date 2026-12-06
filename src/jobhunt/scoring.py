"""Score a job against your resume, and pull recruiter contacts out of the posting.

Contacts come only from the posting itself. Anything Claude returns that isn't literally
in the posting is thrown away, so nothing is guessed or looked up elsewhere.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from jobhunt.db import Job
from jobhunt.llm import Ask
from jobhunt.resume import contains_term, to_text

SCORE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "fit": {"type": "integer", "minimum": 0, "maximum": 100},
        "reasons": {
            "type": "string",
            "description": "One or two short sentences",
            "maxLength": 300,
        },
        "keywords": {
            "type": "array",
            "description": "Up to 15 REQUIRED terms an ATS would match: technologies, tools, "
            "methods, certifications, degrees, domain knowledge. 1-3 words each, in the "
            "posting's own words (e.g. 'Python', 'AWS', 'CI/CD'). No soft skills.",
            "items": {"type": "string"},
        },
        "preferred": {
            "type": "array",
            "description": "Up to 10 terms the posting lists as preferred / nice to have, "
            "same style as keywords",
            "items": {"type": "string"},
        },
        "watch_out": {
            "type": "string",
            "description": "Deal-breakers or requirements the candidate may not meet "
            "(years, clearance, citizenship, sponsorship, degree, location). '' if none.",
            "maxLength": 200,
        },
        "recruiter_name": {"type": "string", "description": "Only if in the posting, else ''"},
        "recruiter_email": {"type": "string", "description": "Only if in the posting, else ''"},
        "recruiter_phone": {"type": "string", "description": "Only if in the posting, else ''"},
    },
    "required": [
        "fit",
        "reasons",
        "keywords",
        "preferred",
        "watch_out",
        "recruiter_name",
        "recruiter_email",
        "recruiter_phone",
    ],
    "additionalProperties": False,
}

SCORE_PROMPT = """You screen jobs for one candidate. Score how well this job fits them, 0-100:
90+ strong match they should apply to today; 70-89 good match; 50-69 a stretch; under 50 skip.
Judge on their real experience in the resume and on what they say matters to them.
Be strict about hard requirements they clearly don't meet (years, clearance, citizenship, degree).

WHAT MATTERS TO THE CANDIDATE:
{about_me}

CANDIDATE RESUME:
{resume}

JOB: {title} at {company} ({location})
SALARY: {salary}

JOB DESCRIPTION:
{description}
"""

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE = re.compile(
    r"(?<!\w)(?:\+?\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)|\d{2,4})[\s.-]?\d{3,4}[\s.-]?\d{3,4}(?!\w)"
)
NOT_RECRUITER = re.compile(
    r"^(no-?reply|donotreply|privacy|accommodation|accessibility|eeo|"
    r"legal|support|benefits|ada)\b",
    re.IGNORECASE,
)


def digits(s: str) -> str:
    return re.sub(r"\D", "", s)


def contacts_in(text: str) -> tuple[list[str], list[str]]:
    emails = [
        e.rstrip(".")
        for e in dict.fromkeys(EMAIL.findall(text))
        if not NOT_RECRUITER.match(e.split("@")[0])
    ]
    phones = [p.strip() for p in dict.fromkeys(PHONE.findall(text)) if 10 <= len(digits(p)) <= 15]
    return emails, phones


@dataclass(slots=True)
class Score:
    fit: int
    reasons: str
    keywords: list[str]
    preferred: list[str]
    missing: list[str]
    watch_out: str
    recruiter_name: str | None
    recruiter_email: str | None
    recruiter_phone: str | None
    verdict: str = field(init=False)

    def __post_init__(self) -> None:
        self.verdict = "apply" if self.fit >= 70 else "maybe" if self.fit >= 50 else "skip"


def _terms(values: list[str], limit: int) -> list[str]:
    return list(dict.fromkeys(v.strip() for v in values if v.strip()))[:limit]


def score_job(ask: Ask, job: Job, master: dict[str, Any], about_me: str) -> Score:
    description = job.description or ""
    answer = ask(
        SCORE_PROMPT.format(
            about_me=about_me or "(nothing given)",
            resume=to_text(master),
            title=job.title,
            company=job.company or "unknown company",
            location=job.location or "location not given",
            salary=job.salary or "not listed",
            description=description[:15000],
        ),
        SCORE_SCHEMA,
    )
    keywords = _terms(answer.get("keywords", []), 15)
    preferred = [k for k in _terms(answer.get("preferred", []), 10) if k not in keywords]
    resume_text = to_text(master)
    missing = [k for k in (*keywords, *preferred) if not contains_term(resume_text, k)]

    # Contacts: only what is literally in the posting.
    emails, phones = contacts_in(description)
    email = answer.get("recruiter_email", "").strip()
    if not (email and email.lower() in description.lower()):
        email = emails[0] if emails else ""
    phone = answer.get("recruiter_phone", "").strip()
    if not (phone and len(digits(phone)) >= 10 and digits(phone) in digits(description)):
        phone = phones[0] if phones else ""
    name = answer.get("recruiter_name", "").strip()
    if name and name.lower() not in description.lower():
        name = ""

    return Score(
        fit=max(0, min(100, int(answer.get("fit", 0)))),
        reasons=answer.get("reasons", "").strip(),
        keywords=keywords,
        preferred=preferred,
        missing=missing,
        watch_out=answer.get("watch_out", "").strip(),
        recruiter_name=name or None,
        recruiter_email=email or None,
        recruiter_phone=phone or None,
    )
