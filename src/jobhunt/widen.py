"""Widen my search: job titles next to the ones you search, from labor-market data.

People who search only the titles they already know find fewer jobs. In a randomized trial,
showing job seekers related occupations (from labor-market data) broadened their search and
raised job interviews by 44%, and by 75% for those who had searched narrowly (Belot, Kircher
and Muller, Review of Economic Studies, 2019; https://docs.iza.org/dp10068.pdf).

The data here is O*NET's: each occupation's most related occupations, and the job titles
people in them use. Job Hunter downloads four of its files once onto this Mac
(~/JobHunt/onet/) and counts the matching listings in Explore. A suggestion is a title to
look at, not a promise you're qualified: read the postings.

This page includes information from the O*NET 31.0 Database by the U.S. Department of Labor,
Employment and Training Administration (USDOL/ETA). Used under the CC BY 4.0 license.
O*NET(R) is a trademark of USDOL/ETA.
"""

from __future__ import annotations

import csv
import io
import re
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

VERSION = "31.0"
BASE = "https://www.onetcenter.org/dl_files/database/db_31_0_csv/"
FILES = ("occupation_data.csv", "related_occupations.csv", "sample_of_reported_titles.csv",
         "job_titles.csv")  # fmt: skip
CREDIT = (
    "Related occupations and titles from the O*NET 31.0 Database by the U.S. Department of "
    "Labor, Employment and Training Administration (USDOL/ETA), used under the CC BY 4.0 "
    "license; USDOL/ETA has not approved, endorsed or tested how Job Hunter uses it. "
    "O*NET® is a trademark of USDOL/ETA."
)
EVIDENCE = "https://docs.iza.org/dp10068.pdf"
MAX_RELATED = 8
TITLES_EACH = 4
VAGUE = 8
_FILLER = {
    "senior", "sr", "junior", "jr", "lead", "staff", "principal", "i", "ii", "iii", "iv",
    "entry", "level", "remote", "contract", "the", "a", "an", "of", "and", "for", "w2", "c2c",
}  # fmt: skip

Fetch = Callable[[str], str]


def folder(root: Path) -> Path:
    return root / "onet"


def _words(title: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9+#]+", title.lower()) if w not in _FILLER]


def _plain(title: str) -> str:
    """'Operations Research Analyst (Ops Research Analyst)': without the part in brackets."""
    return " ".join(re.sub(r"\([^)]*\)", " ", title).split()) or title


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


@dataclass(slots=True)
class Onet:
    names: dict[str, str] = field(default_factory=dict)  # SOC code -> occupation title
    related: dict[str, list[tuple[str, str]]] = field(default_factory=dict)  # -> (code, tier)
    common: dict[str, list[str]] = field(default_factory=dict)  # titles people use, common first
    # "data analyst" -> {code: weight}: how surely the title means that occupation.
    by_title: dict[str, dict[str, float]] = field(default_factory=dict)
    vocab: set[str] = field(default_factory=set)

    @classmethod
    def from_texts(cls, texts: dict[str, str]) -> Onet:
        def rows(name: str) -> list[dict[str, str]]:
            return list(csv.DictReader(io.StringIO(texts[name].lstrip("\ufeff"))))

        o = cls()
        for r in rows("occupation_data.csv"):
            o.names[r["O*NET-SOC Code"]] = r["Title"]
            o._title(r["Title"], r["O*NET-SOC Code"], 10)
        for r in rows("related_occupations.csv"):
            o.related.setdefault(r["O*NET-SOC Code"], []).append(
                (r["Related O*NET-SOC Code"], r["Relatedness Tier"])
            )
        shown: dict[str, list[str]] = {}
        rest: dict[str, list[str]] = {}
        for r in rows("sample_of_reported_titles.csv"):
            code, title = r["O*NET-SOC Code"], _plain(r["Reported Job Title"])
            yes = r.get("Shown in My Next Move") == "Y"
            (shown if yes else rest).setdefault(code, []).append(title)
            o._title(title, code, 6 if yes else 3)
        for code in set(shown) | set(rest):
            o.common[code] = [*shown.get(code, []), *rest.get(code, [])]
        for r in rows("job_titles.csv"):
            # More sources reporting a title for an occupation: more sure.
            weight = len([x for x in r.get("Source(s)", "").split(",") if x.strip()]) or 1
            for t in (r.get("Job Title", ""), r.get("Short Title", "")):
                if t:
                    o._title(t, r["O*NET-SOC Code"], weight)
        return o

    def _title(self, title: str, code: str, weight: float) -> None:
        words = _words(_plain(title))
        key = " ".join(words)
        if key:
            got = self.by_title.setdefault(key, {})
            got[code] = max(got.get(code, 0), weight)
            self.vocab.update(words)

    def candidates(self, title: str, most: int = 4) -> list[str]:
        """Occupations a title may belong to, likeliest first: the same title, else the
        closest ones by words in common. Words O*NET never uses (python, react) are left
        out, so "Python Developer" is read as "Developer"."""
        words = [w for w in _words(title) if w in self.vocab]
        key = " ".join(words)
        if not key:
            return []
        if len(words) == 1 and len(self.by_title.get(key, {})) > VAGUE:
            return []  # "Engineer" alone could be any of 40 occupations
        if key in self.by_title:
            score = dict(self.by_title[key])
        else:
            want = set(words)
            best, score = 0.0, {}
            for other, codes in self.by_title.items():
                have = set(other.split())
                common = len(want & have)
                if not common:
                    continue
                sim = common / len(want | have)
                if sim > best:
                    best, score = sim, {}
                if sim == best:
                    for c, w in codes.items():
                        score[c] = score.get(c, 0) + w
            if best < 0.5:
                return []
        # Ties and near-ties: the occupation whose own name has the words searched for.
        want = {_stem(w) for w in words}
        for c in score:
            score[c] += 3 * len(want & {_stem(w) for w in _words(self.names.get(c, ""))})
        return sorted(score, key=lambda c: (-score[c], c))[:most]

    def vague(self, key: str) -> bool:
        """A one-word title several occupations use: "engineer", "analyst"."""
        return " " not in key and len(self.by_title.get(key, {})) > 3

    def occupation(self, title: str) -> str:
        got = self.candidates(title, 1)
        return got[0] if got else ""


_CACHE: dict[Path, Onet] = {}
_LOCK = threading.Lock()


def ready(root: Path) -> bool:
    return all((folder(root) / f).exists() for f in FILES)


def download(root: Path, fetch: Fetch) -> None:
    """The O*NET files this needs, once (about 7 MB from onetcenter.org)."""
    out = folder(root)
    out.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        target = out / name
        if target.exists():
            continue
        text = fetch(BASE + name)
        if not text.startswith(("O*NET-SOC Code", "﻿O*NET-SOC Code")):
            raise ValueError(f"O*NET's {name} didn't look right; try again later.")
        tmp = target.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(target)
    with _LOCK:
        _CACHE.pop(out, None)


def load(root: Path) -> Onet:
    out = folder(root)
    with _LOCK:
        if out not in _CACHE:
            texts = {f: (out / f).read_text(encoding="utf-8") for f in FILES}
            _CACHE[out] = Onet.from_texts(texts)
        return _CACHE[out]


class Counter(Protocol):
    """How many Explore listings have titles like these (explore.ListingStore is one)."""

    def title_counts(self, titles: Iterable[str]) -> dict[str, int]: ...

    def title_count_any(self, titles: Iterable[str]) -> int: ...


def suggest(
    onet: Onet,
    term: str,
    mine: Iterable[str],
    listings: Counter,
    code: str = "",
) -> dict[str, Any]:
    """The occupation a search term belongs to (or `code`, if you picked another), the other
    ones it may belong to, and its related occupations: for each, the titles people use for
    it and how many Explore listings have them in their title. Titles you already search
    (`mine`) are left out, and so are one-word titles many occupations share (Engineer)."""
    seen = {" ".join(_words(t)) for t in [*mine, term]}
    maybe = onet.candidates(term)
    if code and code not in onet.names:
        raise KeyError(code)
    code = code or (maybe[0] if maybe else "")
    out: dict[str, Any] = {
        "term": term,
        "occupation": {"code": code, "title": onet.names[code]} if code else None,
        "others": [{"code": c, "title": onet.names.get(c, c)} for c in maybe if c != code],
        "related": [],
        "credit": CREDIT,
        "evidence": EVIDENCE,
    }
    if not code:
        return out
    for other, tier in onet.related.get(code, [])[:MAX_RELATED]:
        titles = [
            t for t in dict.fromkeys([*onet.common.get(other, []), onet.names.get(other, "")])
            if t and (key := " ".join(_words(t))) not in seen and not onet.vague(key)
        ][:TITLES_EACH]  # fmt: skip
        counts = listings.title_counts(titles)
        out["related"].append({
            "code": other,
            "title": onet.names.get(other, other),
            "close": tier.endswith("Short"),  # O*NET's "Primary-Short": the most related
            "titles": sorted(({"title": t, "count": counts.get(t, 0)} for t in titles),
                             key=lambda x: -x["count"]),
            "count": listings.title_count_any(titles),
        })  # fmt: skip
    return out
