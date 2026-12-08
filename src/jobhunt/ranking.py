"""What Explore knows about each listing, worked out once when it is saved (no AI):

- workplace: remote, hybrid or on-site (or not stated);
- job types: contract, full-time, C2C, W2, contract-to-hire, part-time, internship, new grad;
- experience level: junior, mid, senior or lead, from the title, then "N+ years";
- yearly pay, for sorting by pay;
- match: how much of your resume the listing mentions, 0-100.

The match is plain word matching: the share of your resume's skills the listing mentions
(up to 8 count fully) and how many of the words in its title (python, backend, developer)
are words from your own titles and skills. It is a way to sort, not a judgement; adding a
job still scores it properly against your resume.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

WORKPLACES = ("remote", "hybrid", "onsite")
KINDS = ("contract", "fulltime", "c2c", "w2", "c2h", "parttime", "internship", "newgrad")
LEVELS = ("junior", "mid", "senior", "lead")

_HYBRID = re.compile(r"\bhybrid\b", re.I)
_ONSITE = re.compile(r"\b(on[\s-]?site|in[\s-]office|onsite)\b", re.I)
_REMOTE = re.compile(r"\b(remote|work from home|wfh|telecommut\w*|anywhere)\b", re.I)


def workplace(remote: bool | None, location: str, title: str, job_type: str) -> str:
    where = f"{location} {title} {job_type}"
    if _HYBRID.search(where):
        return "hybrid"
    if remote or _REMOTE.search(where):
        return "remote"
    if remote is False or _ONSITE.search(where):
        return "onsite"
    return ""


KIND_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("c2h", re.compile(
        r"\b(contract[\s-]to[\s-]hire|c2h|contract to perm\w*|temp[\s-]to[\s-]hire)\b", re.I)),
    ("c2c", re.compile(r"\b(c2c|corp[\s-]to[\s-]corp|corp2corp)\b", re.I)),
    ("w2", re.compile(r"\bw-?2\b", re.I)),
    ("contract", re.compile(
        r"\b(contract\w*|freelance|1099|c2c|corp[\s-]to[\s-]corp|w-?2 contract|temporary)\b",
        re.I)),
    ("fulltime", re.compile(r"\b(full[\s-]?time|permanent|fte|direct hire)\b", re.I)),
    ("parttime", re.compile(r"\bpart[\s-]?time\b", re.I)),
    ("internship", re.compile(r"\b(intern|internship|co-op)\b", re.I)),
    ("newgrad", re.compile(
        r"\b(new[\s-]?grad(uate)?s?|recent (college )?grad(uate)?s?|university grad(uate)?s?|"
        r"early[\s-]career|entry[\s-]level|graduate (program|programme|engineer|developer|"
        r"scheme|role)|class of 20\d\d)\b", re.I)),
]  # fmt: skip


_CONTRACT_TEXT = re.compile(
    r"\b(contract (role|position|opportunity|assignment|engagement|basis|term|duration|length)|"
    r"contract[\s-]to[\s-]hire|independent contractor|c2c|corp[\s-]to[\s-]corp|1099|"
    r"w-?2 contract|contractor role|fixed[\s-]term contract|duration:\s*\d+\s*months?)\b",
    re.I,
)


def kinds(job_type: str, title: str, description: str) -> list[str]:
    """Job types the listing states: its own labels and title, then clear phrases in the
    start of its text ("we hold government contracts" doesn't make a job a contract)."""
    labels = f"{job_type} {title}"
    text = description[:3000]
    out = [k for k, rule in KIND_RULES if rule.search(labels)]
    out += [k for k, rule in KIND_RULES if k != "contract" and rule.search(text)]
    if _CONTRACT_TEXT.search(text):
        out.append("contract")
    if "c2c" in out or "c2h" in out or "w2" in out:
        out.append("contract")
    return [k for k in KINDS if k in out]


_JUNIOR = re.compile(r"\b(junior|jr\.?|entry[\s-]level|associate|graduate|new grad|intern)\b", re.I)
_SENIOR = re.compile(r"\b(senior|sr\.?|iii|iv)\b", re.I)
_LEAD = re.compile(r"\b(lead|principal|staff|architect|head of|manager|director|vp|chief)\b", re.I)
_YEARS = re.compile(r"\b(\d{1,2})\s*\+?\s*(?:-\s*\d{1,2}\s*)?(?:years|yrs)\b", re.I)


def level(title: str, description: str) -> str:
    if _LEAD.search(title):
        return "lead"
    if _SENIOR.search(title):
        return "senior"
    if _JUNIOR.search(title):
        return "junior"
    years = [int(n) for n in _YEARS.findall(description[:4000]) if int(n) <= 25]
    if not years:
        return ""
    n = min(years)
    return "junior" if n <= 2 else "mid" if n <= 5 else "senior"


_PER_YEAR = (
    ("hour", 2080), ("hr", 2080), ("day", 260), ("week", 52), ("month", 12),
    ("year", 1), ("annum", 1), ("annual", 1),
)  # fmt: skip


def pay_value(salary: str) -> float | None:
    """The lowest yearly figure a pay text gives ('$90-$110 hourly' -> 187200)."""
    text = (salary or "").lower().replace(",", "")
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)]
    nums = [n for n in nums if n >= 10]
    if not nums:
        return None
    low = min(nums)
    if re.search(r"\d\s*k\b", text):
        low *= 1000
    per = next((m for word, m in _PER_YEAR if word in text), 0)
    if not per:
        per = 2080 if low < 300 else 1  # a bare 70 is an hourly rate; 120000 is a year
    value = low * per
    return value if 10_000 <= value <= 2_000_000 else None


# --- the resume match -----------------------------------------------------------------

GENERIC = {
    "and", "the", "for", "with", "of", "in", "at", "to", "a", "an", "senior", "sr", "junior",
    "jr", "lead", "principal", "staff", "ii", "iii", "iv", "remote", "contract", "hybrid",
    "level", "mid", "i", "us", "usa",
}  # fmt: skip


@dataclass(slots=True)
class ResumeTerms:
    skills: list[str] = field(default_factory=list)
    title_words: set[str] = field(default_factory=set)

    @property
    def empty(self) -> bool:
        return not self.skills and not self.title_words

    def fingerprint(self) -> str:
        text = "|".join(self.skills) + "#" + "|".join(sorted(self.title_words))
        return hashlib.sha1(text.encode()).hexdigest()[:16]

    def _pattern(self) -> re.Pattern[str] | None:
        if not self.skills:
            return None
        alts = sorted({re.escape(s) for s in self.skills}, key=len, reverse=True)
        return re.compile(r"(?<![a-z0-9+#])(" + "|".join(alts) + r")(?![a-z0-9+#])")


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9+#.]+", text.lower())


def resume_terms(master: dict[str, Any] | None) -> ResumeTerms:
    """Your skills and the words of your own job titles, from the master resume."""
    if not master:
        return ResumeTerms()
    skills: dict[str, None] = {}
    for group in master.get("skills") or []:
        for item in group.get("items") or []:
            s = " ".join(str(item).lower().split())
            if 1 < len(s) <= 40 or s in ("c", "r", "go"):
                skills[s] = None
    titles = [str(master.get("headline") or "")]
    titles += [str(e.get("title") or "") for e in master.get("experience") or []]
    title_words = {w.strip(".") for t in titles for w in _words(t)} - GENERIC
    title_words |= {s for s in skills if " " not in s}
    return ResumeTerms(skills=list(skills), title_words={w for w in title_words if w})


class Matcher:
    def __init__(self, terms: ResumeTerms) -> None:
        self.terms = terms
        self._skills = terms._pattern()

    def score(self, title: str, text: str) -> int | None:
        if self.terms.empty:
            return None
        found = set(self._skills.findall(f"{title}\n{text}".lower())) if self._skills else set()
        enough = min(8, max(1, len(self.terms.skills)))
        skill_part = min(1.0, len(found) / enough)
        words = [w.strip(".") for w in _words(title)]
        words = [w for w in words if w and w not in GENERIC]
        title_part = (
            sum(1 for w in words if w in self.terms.title_words) / len(words) if words else 0.0
        )
        return round(100 * (0.7 * skill_part + 0.3 * title_part))


def matcher_for(master: dict[str, Any] | None) -> Matcher:
    return Matcher(resume_terms(master))


def tags(
    *,
    remote: bool | None,
    location: str,
    title: str,
    job_type: str,
    description: str,
    salary: str,
) -> dict[str, Any]:
    """The columns Explore filters and sorts on."""
    return {
        "workplace": workplace(remote, location, title, job_type),
        "kinds": " " + " ".join(kinds(job_type, title, description)) + " ",
        "level": level(title, description),
        "pay_value": pay_value(salary),
    }
