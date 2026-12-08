"""What the government's own H-1B records say about an employer: research help, not a verdict.

Two free, public data sets, both downloaded by you in your browser (the Labor Department's
site refuses automated downloads) and imported on this Mac into ~/JobHunt/h1b.db:

- DOL OFLC LCA disclosure files (LCA_Disclosure_Data_FY2026_Q1.xlsx ... Q4): one row per
  Labor Condition Application, the wage filing an employer makes before an H-1B petition.
  Only certified H-1B applications are kept: employer, job title, SOC code, worksite state,
  wage level (I-IV), offered wage and whether it was for a new hire or a transfer.
  https://www.dol.gov/agencies/eta/foreign-labor/performance
- The USCIS H-1B Employer Data Hub (a CSV per fiscal year): petitions USCIS approved and
  denied per employer, including New Employment (which includes F-1 to H-1B changes of status)
  and Change of Employer. https://www.uscis.gov/tools/reports-and-studies/h-1b-employer-data-hub

What they can't tell you: an LCA is not a petition or an approval; counts include renewals
and transfers; staffing firms file many; big companies file under several legal names; and
none of it says whether a given team will sponsor a new graduate. Employers are matched to a
listing's company by name, so the panel shows which legal names it matched.
"""

from __future__ import annotations

import csv
import io
import re
import sqlite3
import statistics
import threading
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from datetime import date
from pathlib import Path
from typing import Any

from jobhunt import discover

Say = Callable[[str], None]
DOL_PAGE = "https://www.dol.gov/agencies/eta/foreign-labor/performance"
USCIS_PAGE = "https://www.uscis.gov/tools/reports-and-studies/h-1b-employer-data-hub"
CAVEATS = [
    "An LCA is a wage filing made before a petition: not a petition, an approval or a promise.",
    "Counts include renewals and transfers, and one LCA can cover several people.",
    "Big companies file under several legal names; check the names matched below.",
    "None of this says whether this team sponsors new graduates. Ask the recruiter.",
]
YEAR_UNITS = {"year": 1, "hour": 2080, "week": 52, "bi-weekly": 26, "biweekly": 26, "month": 12}
LEVELS = ("I", "II", "III", "IV")
_CAP_EXEMPT_NAME = re.compile(
    r"\b(university|college|school of medicine|institute of technology|medical center|"
    r"hospital|research institute|research foundation|national laboratory|health system)\b",
    re.I,
)
# Words a big company's other legal names add to its name ("AMAZON WEB SERVICES INC",
# "META PLATFORMS INC", "GOOGLE PUBLIC SECTOR LLC"). A one-word company also matches legal
# names that start with its name and add only these; "META SOFT INC" is someone else.
ENTITY_WORDS = discover.DESCRIPTORS | discover.SUFFIXES | {
    "com", "web", "service", "platforms", "platform", "payments", "advertising", "capital",
    "data", "development", "center", "centre", "logistics", "retail", "operations", "digital",
    "cloud", "enterprise", "enterprises", "north", "americas", "technical", "engineering",
    "research", "federal", "public", "sector", "fulfillment", "devices", "health", "media",
    "payment", "commerce", "networks", "d", "b", "a", "dba", "pbc", "u", "s",
}  # fmt: skip
_WORD = re.compile(r"[a-z0-9+#]+")
_STOP = {
    "and", "of", "the", "for", "in", "i", "ii", "iii", "iv", "sr", "jr", "senior", "junior",
    "lead", "staff", "principal", "associate", "level", "a", "an", "to", "with", "new", "grad",
}  # fmt: skip


def path(root: Path) -> Path:
    return root / "h1b.db"


def name_keys(name: str) -> tuple[str, str, str]:
    """(whole name, name without words like Technologies, first word) for matching."""
    words = discover.name_words(name)
    return "".join(words), "".join(discover.core_words(name)), (words[0] if words else "")


# --- reading the files -------------------------------------------------------------------


def _norm(header: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(header or "").lower())


def _num(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    text = re.sub(r"[^0-9.\-]", "", str(value or ""))
    try:
        return float(text) if text not in ("", "-", ".") else 0.0
    except ValueError:
        return 0.0


def _annual(value: Any, unit: Any) -> float | None:
    amount = _num(value)
    per = YEAR_UNITS.get(str(unit or "").strip().lower())
    return round(amount * per) if amount and per else None


def _fiscal_year(file: Path, decided: str) -> str:
    m = re.search(r"FY\s*_?(20\d\d)", file.name, re.I)
    if m:
        return m.group(1)
    try:
        d = date.fromisoformat(decided[:10])
    except ValueError:
        return ""
    return str(d.year + (d.month >= 10))  # the federal fiscal year starts on 1 October


def _day(value: Any) -> str:
    if hasattr(value, "isoformat"):
        return value.isoformat()[:10]
    text = str(value or "").strip()
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}" if m else text[:10]


def _rows_xlsx(file: Path) -> Iterator[dict[str, Any]]:
    from openpyxl import load_workbook

    wb = load_workbook(file, read_only=True, data_only=True)
    try:
        rows = wb.worksheets[0].iter_rows(values_only=True)
        header = [_norm(h) for h in next(rows, ())]
        for row in rows:
            yield dict(zip(header, row, strict=False))
    finally:
        wb.close()


def _rows_csv(file: Path) -> Iterator[dict[str, Any]]:
    raw = file.read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):  # Tableau's "crosstab" downloads
        text = raw.decode("utf-16")
    else:
        text = raw.decode("utf-8-sig", errors="replace")
    first = text.split("\n", 1)[0]
    delim = "\t" if first.count("\t") > first.count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    header = [_norm(h) for h in next(reader, [])]
    for row in reader:
        yield dict(zip(header, row, strict=False))


def rows(file: Path) -> Iterator[dict[str, Any]]:
    """Each row of a downloaded file, keyed by its column name in lower case without spaces
    or punctuation ("Fiscal Year" -> "fiscalyear")."""
    if file.suffix.lower() in (".xlsx", ".xlsm"):
        return _rows_xlsx(file)
    return _rows_csv(file)


def kind(header: Iterable[str]) -> str:
    """Which data set a file is from, by its columns: "lca", "uscis" or ""."""
    cols = set(header)
    if {"casenumber", "employername", "visaclass"} <= cols:
        return "lca"
    if any("employer" in c for c in cols) and any("approval" in c for c in cols):
        return "uscis"
    return ""


# --- the store ---------------------------------------------------------------------------


class H1BStore:
    def __init__(self, file: Path) -> None:
        file.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(file, check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS lca (
                case_no  TEXT PRIMARY KEY,
                fy       TEXT NOT NULL,
                employer TEXT NOT NULL,
                key      TEXT NOT NULL,
                core     TEXT NOT NULL,
                first    TEXT NOT NULL,
                title    TEXT NOT NULL,
                soc      TEXT NOT NULL,
                soc_title TEXT NOT NULL,
                state    TEXT NOT NULL,
                level    TEXT NOT NULL,
                wage     REAL,
                new_hire INTEGER NOT NULL,
                transfer INTEGER NOT NULL,
                naics    TEXT NOT NULL,
                decided  TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS lca_key ON lca (key);
            CREATE INDEX IF NOT EXISTS lca_core ON lca (core);
            CREATE INDEX IF NOT EXISTS lca_first ON lca (first);
            CREATE TABLE IF NOT EXISTS uscis (
                fy         TEXT NOT NULL,
                employer   TEXT NOT NULL,
                key        TEXT NOT NULL,
                core       TEXT NOT NULL,
                first      TEXT NOT NULL,
                state      TEXT NOT NULL,
                naics      TEXT NOT NULL,
                new_ok     INTEGER NOT NULL,  -- New Employment (or Initial) approvals
                new_no     INTEGER NOT NULL,
                transfer_ok INTEGER,          -- Change of Employer approvals (newer files)
                continuing_ok INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS uscis_key ON uscis (key);
            CREATE INDEX IF NOT EXISTS uscis_core ON uscis (core);
            CREATE INDEX IF NOT EXISTS uscis_first ON uscis (first);
            CREATE TABLE IF NOT EXISTS imports (
                file TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                fy   TEXT NOT NULL,
                rows INTEGER NOT NULL,
                at   TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS matched (
                company TEXT PRIMARY KEY,
                lca     INTEGER NOT NULL,
                new_ok  INTEGER NOT NULL
            );
            """
        )

    def close(self) -> None:
        self._conn.close()

    # --- importing --------------------------------------------------------------------

    def import_file(self, file: Path, say: Say = lambda _m: None) -> str:
        """Import one downloaded file (LCA .xlsx, or a USCIS Data Hub .csv). Importing the
        same data again replaces it. Returns a one-line summary."""
        it = rows(file)
        try:
            first = next(it)
        except StopIteration:
            raise ValueError(f"{file.name} is empty.") from None
        what = kind(first.keys())
        if what == "lca":
            n, fy = self._import_lca(file, [first], it, say)
            label = f"{n:,} certified H-1B LCAs (FY{fy})"
        elif what == "uscis":
            n, fy = self._import_uscis([first], it)
            label = f"{n:,} USCIS employer rows (FY{fy})"
        else:
            raise ValueError(
                f"{file.name} isn't a DOL LCA disclosure file or a USCIS H-1B Employer Data "
                "Hub file (its columns don't match either)."
            )
        with self._lock, self._conn as c:
            c.execute(
                "INSERT OR REPLACE INTO imports VALUES (?, ?, ?, ?, ?)",
                (file.name, what, fy, n, date.today().isoformat()),
            )
            c.execute("DELETE FROM matched")  # work the matches out again
        return f"{file.name}: {label}."

    def _import_lca(
        self, file: Path, head: list[dict[str, Any]], rest: Iterator[dict[str, Any]], say: Say
    ) -> tuple[int, str]:
        n, fy, batch = 0, "", []
        seen = 0

        def flush() -> None:
            with self._lock, self._conn as c:
                c.executemany(
                    "INSERT OR REPLACE INTO lca VALUES "
                    "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    batch,
                )
            batch.clear()

        for r in _chain(head, rest):
            seen += 1
            if seen % 50_000 == 0:
                say(f"  {seen:,} rows read, {n:,} kept...")
            if str(r.get("visaclass") or "").strip().upper() != "H-1B":
                continue
            if str(r.get("casestatus") or "").strip().lower() != "certified":
                continue
            employer = " ".join(str(r.get("employername") or "").split())
            if not employer:
                continue
            decided = _day(r.get("decisiondate"))
            fy = fy or _fiscal_year(file, decided)
            key, core, first = name_keys(employer)
            level = str(r.get("pwwagelevel") or "").strip().upper()
            batch.append((
                str(r.get("casenumber") or "").strip(), fy, employer[:200], key, core, first,
                " ".join(str(r.get("jobtitle") or "").split())[:200],
                str(r.get("soccode") or "").strip()[:10],
                " ".join(str(r.get("soctitle") or "").split())[:120],
                str(r.get("worksitestate") or "").strip().upper()[:2],
                level if level in LEVELS else "",
                _annual(r.get("wagerateofpayfrom"), r.get("wageunitofpay")),
                int(_num(r.get("newemployment"))), int(_num(r.get("changeemployer"))),
                str(r.get("naicscode") or "").strip()[:6], decided,
            ))  # fmt: skip
            n += 1
            if len(batch) >= 5000:
                flush()
        flush()
        return n, fy

    def _import_uscis(
        self, head: list[dict[str, Any]], rest: Iterator[dict[str, Any]]
    ) -> tuple[int, str]:
        cols = list(head[0].keys())

        def col(*wants: str, avoid: tuple[str, ...] = ()) -> str | None:
            return next(
                (c for c in cols if all(w in c for w in wants) and not any(a in c for a in avoid)),
                None,
            )

        employer = col("employer")
        year = col("fiscalyear") or col("year")
        state = col("state")
        naics = col("naics")
        new_ok = col("newemployment", "approv") or col("initial", "approv")
        new_no = col("newemployment", "denial") or col("initial", "denial")
        moved = col("changeofemployer", "approv") or col("changeemployer", "approv")
        cont = col("continu", "approv")
        if not (employer and year and new_ok):
            raise ValueError("That USCIS file is missing the employer, year or approval columns.")
        out: dict[tuple[str, str, str], list[Any]] = {}
        for r in _chain(head, rest):
            name = " ".join(str(r.get(employer) or "").split())
            fy = re.sub(r"\D", "", str(r.get(year) or ""))[:4]
            if not name or not fy:
                continue
            where = str(r.get(state) or "").strip().upper()[:2] if state else ""
            got = out.setdefault((fy, name, where), [str(r.get(naics) or "")[:6], 0, 0, 0, 0])
            got[1] += int(_num(r.get(new_ok)))
            got[2] += int(_num(r.get(new_no))) if new_no else 0
            got[3] = got[3] + int(_num(r.get(moved))) if moved else None
            got[4] += int(_num(r.get(cont))) if cont else 0
        years = sorted({fy for fy, _, _ in out})
        with self._lock, self._conn as c:
            c.executemany("DELETE FROM uscis WHERE fy = ?", [(y,) for y in years])
            c.executemany(
                "INSERT INTO uscis VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (fy, name[:200], *name_keys(name), where, *vals)
                    for (fy, name, where), vals in out.items()
                ],
            )
        return len(out), ",".join(years)

    def status(self) -> dict[str, Any]:
        with self._lock:
            files = [dict(r) for r in self._conn.execute("SELECT * FROM imports ORDER BY at, file")]
            lca = self._conn.execute("SELECT count(*), max(fy) FROM lca").fetchone()
            uscis = self._conn.execute("SELECT count(*), max(fy) FROM uscis").fetchone()
        return {
            "files": files,
            "lca": lca[0] or 0, "lca_latest": lca[1] or "",
            "uscis": uscis[0] or 0, "uscis_latest": uscis[1] or "",
            "dol_page": DOL_PAGE, "uscis_page": USCIS_PAGE,
        }  # fmt: skip

    def has_data(self) -> bool:
        with self._lock:
            return bool(self._conn.execute("SELECT 1 FROM imports LIMIT 1").fetchone())

    # --- looking an employer up ---------------------------------------------------------

    def _where(self, company: str) -> tuple[str, list[str]]:
        """Rows filed under this company's name: the same name, the same name without words
        like Technologies, or (for a one-word name) its other legal names, e.g. Amazon:
        AMAZON.COM SERVICES LLC, AMAZON WEB SERVICES INC (see ENTITY_WORDS)."""
        key, core, first = name_keys(company)
        if len(key) < 2:
            return "0", []
        keys = sorted({key, core} - {""})
        sql = f"(key IN ({','.join('?' * len(keys))}) OR core IN ({','.join('?' * len(keys))})"
        args = [*keys, *keys]
        words = discover.name_words(company)
        if len(words) == 1 and len(first) >= 4 and first not in discover.GENERIC:
            with self._lock:
                names = {
                    r[0]
                    for table in ("lca", "uscis")
                    for r in self._conn.execute(
                        f"SELECT DISTINCT employer FROM {table} WHERE first = ?", (first,)
                    )
                }
            same = sorted(
                n for n in names
                if all(w in ENTITY_WORDS or w == first for w in discover.name_words(n)[1:])
            )  # fmt: skip
            if same:
                sql += f" OR employer IN ({','.join('?' * len(same))})"
                args += same
        return sql + ")", args

    def summary(self, company: str, title: str = "", state: str = "") -> dict[str, Any] | None:
        """The panel for one job: None when the company isn't in the imported data."""
        if not company.strip():
            return None
        where, args = self._where(company)
        with self._lock:
            c = self._conn
            filed = c.execute(f"SELECT * FROM lca WHERE {where}", args).fetchall()
            approved = c.execute(
                f"SELECT fy, employer, naics, SUM(new_ok) AS new_ok, SUM(new_no) AS new_no, "
                f"SUM(transfer_ok) AS transfer_ok, SUM(continuing_ok) AS continuing_ok "
                f"FROM uscis WHERE {where} GROUP BY fy, employer ORDER BY fy DESC",
                args,
            ).fetchall()
        if not filed and not approved:
            return None
        names = Counter(r["employer"] for r in filed)
        for r in approved:
            names[r["employer"]] += 0
        latest = max((r["fy"] for r in filed), default="")
        recent = [r for r in filed if r["fy"] == latest]
        out: dict[str, Any] = {
            "company": company,
            "names": [n for n, _ in names.most_common(6)],
            "lca": _lca_part(recent, latest, title, state) if recent else None,
            "lca_years": dict(sorted(Counter(r["fy"] for r in filed).items(), reverse=True)),
            "uscis": _uscis_part(approved),
            "cap_exempt": _cap_exempt(names, filed, approved),
            "caveats": CAVEATS,
            "sources": {"dol": DOL_PAGE, "uscis": USCIS_PAGE},
        }
        return out

    def matches(self, companies: Iterable[str]) -> dict[str, tuple[int, int]]:
        """For Explore: each company with any record, as (LCAs in the latest year, USCIS new
        employment approvals in the latest year). Worked out once per company and import."""
        names = {n for n in companies if n and n.strip()}
        out: dict[str, tuple[int, int]] = {}
        with self._lock:
            c = self._conn
            known = {
                r["company"]: (r["lca"], r["new_ok"])
                for r in c.execute("SELECT * FROM matched").fetchall()
            }
            latest = c.execute("SELECT max(fy) FROM lca").fetchone()[0] or ""
            latest_u = c.execute("SELECT max(fy) FROM uscis").fetchone()[0] or ""
            todo = []
            for n in names:
                if n in known:
                    got = known[n]
                else:
                    where, args = self._where(n)
                    lca = c.execute(
                        f"SELECT count(*) FROM lca WHERE fy = ? AND {where}", [latest, *args]
                    ).fetchone()[0]
                    new_ok = c.execute(
                        f"SELECT COALESCE(SUM(new_ok), 0) FROM uscis WHERE fy = ? AND {where}",
                        [latest_u, *args],
                    ).fetchone()[0]
                    got = (lca, new_ok)
                    todo.append((n, *got))
                if got[0] or got[1]:
                    out[n] = got
            if todo:
                with c:
                    c.executemany("INSERT OR REPLACE INTO matched VALUES (?, ?, ?)", todo)
        return out


def _chain(head: list[dict[str, Any]], rest: Iterator[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    yield from head
    yield from rest


def _words(title: str) -> set[str]:
    return {w for w in _WORD.findall(title.lower()) if w not in _STOP and len(w) > 1}


def _lca_part(recent: list[sqlite3.Row], fy: str, title: str, state: str) -> dict[str, Any]:
    def describe(rs: list[sqlite3.Row]) -> dict[str, Any]:
        levels = Counter(r["level"] for r in rs if r["level"])
        wages = [r["wage"] for r in rs if r["wage"]]
        return {
            "count": len(rs),
            "levels": {lv: levels.get(lv, 0) for lv in LEVELS},
            "entry_share": round(100 * (levels["I"] + levels["II"]) / sum(levels.values()))
            if levels
            else None,
            "median_wage": round(statistics.median(wages)) if wages else None,
            "new_hires": sum(r["new_hire"] for r in rs),
            "transfers": sum(r["transfer"] for r in rs),
        }

    out = {"fy": fy, **describe(recent)}
    out["titles"] = Counter(r["title"].title() for r in recent).most_common(5)
    want = _words(title)
    if want:
        # This employer's filings for titles like this one: most of its words in common.
        like = [r for r in recent if len(want & _words(r["title"])) >= max(1, len(want) // 2 + 1)]
        out["similar"] = describe(like) | {"title": title} if like else {"count": 0, "title": title}
    if state:
        here = [r for r in recent if r["state"] == state]
        out["state"] = {"state": state, "count": len(here)}
    return out


def _uscis_part(approved: list[sqlite3.Row]) -> list[dict[str, Any]]:
    years: dict[str, dict[str, int]] = {}
    for r in approved:
        y = years.setdefault(r["fy"], {"new_ok": 0, "new_no": 0, "transfer_ok": None,
                                        "continuing_ok": 0})  # fmt: skip
        for k in y:
            if r[k] is not None:  # older files have no Change of Employer column
                y[k] = (y[k] or 0) + r[k]
    return [{"fy": fy, **v} for fy, v in sorted(years.items(), reverse=True)][:3]


def _cap_exempt(names: Counter[str], filed: list[sqlite3.Row], approved: list[sqlite3.Row]) -> str:
    """A hint that the employer may be cap-exempt (no lottery): a university, an affiliated
    hospital or a nonprofit research body. There is no official list, so it's a hint."""
    if any(_CAP_EXEMPT_NAME.search(n) for n in names):
        return "Its name looks like a university, hospital or research institute."
    if any(r["naics"].startswith("6113") for r in filed) or any(
        str(r["naics"]).startswith("61") for r in approved
    ):
        return "It files as an educational institution (NAICS 61)."
    return ""


def text(got: dict[str, Any]) -> str:
    """The panel as plain text (for the terminal)."""
    out = [f"{got['company']}: matched {', '.join(got['names'])}"]
    lca = got["lca"]
    if lca:
        lv = ", ".join(f"{k} {v}" for k, v in lca["levels"].items())
        wage = f", median offered ${lca['median_wage']:,}/yr" if lca["median_wage"] else ""
        out.append(f"FY{lca['fy']} certified H-1B LCAs: {lca['count']:,}{wage}")
        out.append(f"  wage levels: {lv}; new hires {lca['new_hires']}, "
                   f"transfers {lca['transfers']}")  # fmt: skip
        sim = lca.get("similar")
        if sim:
            out.append(f"  titles like {sim['title']!r}: {sim['count']}")
        out.append("  top titles: " + "; ".join(f"{t} ({n})" for t, n in lca["titles"]))
    for y in got["uscis"]:
        moved = "" if y["transfer_ok"] is None else f", {y['transfer_ok']} transfers approved"
        out.append(f"USCIS FY{y['fy']}: {y['new_ok']} new-employment approvals, "
                   f"{y['new_no']} denials{moved}")  # fmt: skip
    if got["cap_exempt"]:
        out.append(f"Possibly cap-exempt (no lottery): {got['cap_exempt']}")
    out += [f"- {c}" for c in got["caveats"]]
    return "\n".join(out)


def state_of(location: str) -> str:
    """The US state code in a job's location ("Austin, TX" -> "TX"), or ""."""
    m = re.search(r",\s*([A-Z]{2})\b", location or "")
    return m.group(1) if m else ""


def downloads(folder: Path) -> list[Path]:
    """Files in your Downloads folder that look like these data sets, by their usual names."""
    if not folder.is_dir():
        return []
    pats = (r"^LCA_Disclosure_Data_FY\d{4}.*\.xlsx$", r"^h1b_datahubexport.*\.csv$",
            r"^Employer Information.*\.csv$", r"^H-?1B.*Employer.*\.csv$")  # fmt: skip
    return sorted(
        p for p in folder.iterdir()
        if p.is_file() and any(re.match(x, p.name, re.I) for x in pats)
    )  # fmt: skip
