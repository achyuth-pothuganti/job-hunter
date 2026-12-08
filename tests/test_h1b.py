"""H-1B records: importing the DOL and USCIS files you download, matching employers by name,
the panel for a job and the Explore filter. Made-up employers in the files' real layouts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook
from test_web import board  # noqa: F401  (fixture)

from jobhunt import cli, explore, h1b
from jobhunt.explore import Filters, Listing

LCA_HEAD = [
    "CASE_NUMBER", "CASE_STATUS", "RECEIVED_DATE", "DECISION_DATE", "VISA_CLASS", "JOB_TITLE",
    "SOC_CODE", "SOC_TITLE", "NEW_EMPLOYMENT", "CHANGE_EMPLOYER", "EMPLOYER_NAME",
    "TRADE_NAME_DBA", "NAICS_CODE", "WORKSITE_STATE", "WAGE_RATE_OF_PAY_FROM",
    "WAGE_UNIT_OF_PAY", "PW_WAGE_LEVEL",
]  # fmt: skip
LCA_ROWS = [
    ["I-1", "Certified", "", "2026-01-05", "H-1B", "Software Engineer", "15-1252.00",
     "Software Developers", 1, 0, "ACME INC", "", "541511", "GA", 120000, "Year", "I"],
    ["I-2", "Certified", "", "2026-02-05", "H-1B", "Senior Software Engineer", "15-1252.00",
     "Software Developers", 0, 1, "Acme Web Services LLC", "", "541511", "CA", 80, "Hour", "III"],
    ["I-3", "Certified", "", "2026-02-07", "H-1B", "Data Analyst", "15-2051.00",
     "Data Scientists", 1, 0, "ACME INC", "", "541511", "GA", 7000, "Month", "II"],
    ["I-4", "Denied", "", "2026-02-07", "H-1B", "Software Engineer", "15-1252.00", "x", 1, 0,
     "ACME INC", "", "541511", "GA", 1, "Year", "I"],  # not certified: left out
    ["I-5", "Certified", "", "2026-02-07", "E-3 Australian", "Engineer", "15-1252.00", "x", 1,
     0, "ACME INC", "", "541511", "GA", 1, "Year", "I"],  # not H-1B: left out
    ["I-6", "Certified", "", "2026-03-01", "H-1B", "Developer", "15-1252.00", "x", 1, 0,
     "ACME SOFT INC", "", "541511", "TX", 90000, "Year", "II"],  # someone else
    ["I-7", "Certified", "", "2026-03-01", "H-1B", "Postdoc", "19-1042.00", "x", 1, 0,
     "Gotham State University", "", "611310", "NY", 60000, "Year", "I"],
]  # fmt: skip
USCIS_OLD = """"Fiscal Year",Employer,"Initial Approval","Initial Denial","Continuing Approval","Continuing Denial",NAICS,"Tax ID",State,City,ZIP
2025,"ACME INC",3,1,10,0,54,1234,GA,ATLANTA,30301
2025,"ACME INC",2,0,1,0,54,1234,CA,SAN JOSE,95112
2025,"GLOBEX CORP",0,0,4,0,51,9876,TX,AUSTIN,73301
"""  # noqa: E501
USCIS_NEW = (
    "Fiscal Year\tEmployer (Petitioner) Name\tTax ID\tIndustry (NAICS) Code\tPetitioner City\t"
    "Petitioner State\tPetitioner Zip Code\tNew Employment Approval\tNew Employment Denial\t"
    "Continuation Approval\tContinuation Denial\tChange of Employer Approval\t"
    "Change of Employer Denial\n"
    "2026\tACME INC\t1234\t54\tATLANTA\tGA\t30301\t5\t1\t12\t0\t4\t0\n"
    "2026\tACME WEB SERVICES LLC\t5678\t54\tSEATTLE\tWA\t98101\t1,200\t0\t3\t0\t0\t0\n"
)


def lca_file(folder: Path, name: str = "LCA_Disclosure_Data_FY2026_Q2.xlsx") -> Path:
    wb = Workbook()
    ws = wb.active
    ws.append(LCA_HEAD)
    for r in LCA_ROWS:
        ws.append(r)
    out = folder / name
    wb.save(out)
    return out


def uscis_files(folder: Path) -> list[Path]:
    old = folder / "h1b_datahubexport-2025.csv"
    old.write_text(USCIS_OLD)
    new = folder / "Employer Information.csv"
    new.write_bytes(USCIS_NEW.encode("utf-16"))  # Tableau's crosstab download
    return [old, new]


@pytest.fixture
def store(tmp_path: Path) -> Any:
    s = h1b.H1BStore(tmp_path / "h1b.db")
    s.import_file(lca_file(tmp_path))
    for f in uscis_files(tmp_path):
        s.import_file(f)
    yield s
    s.close()


def test_import_and_status(store: Any, tmp_path: Path) -> None:
    st = store.status()
    assert st["lca"] == 5 and st["lca_latest"] == "2026"  # certified H-1B only
    assert st["uscis"] == 5 and st["uscis_latest"] == "2026"
    assert [f["kind"] for f in st["files"]].count("uscis") == 2
    # The same file again replaces it (cases by number; USCIS by fiscal year).
    store.import_file(lca_file(tmp_path))
    store.import_file(uscis_files(tmp_path)[0])
    assert store.status()["lca"] == 5 and store.status()["uscis"] == 5
    other = tmp_path / "notes.csv"
    other.write_text("a,b\n1,2\n")
    with pytest.raises(ValueError, match="isn't a DOL LCA"):
        store.import_file(other)


def test_panel_for_a_job(store: Any) -> None:
    got = store.summary("Acme", "Software Engineer", "GA")
    # One-word name: ACME INC and its entity names (Acme Web Services), never ACME SOFT.
    assert set(got["names"]) == {"ACME INC", "Acme Web Services LLC", "ACME WEB SERVICES LLC"}
    lca = got["lca"]
    assert lca["fy"] == "2026" and lca["count"] == 3
    assert lca["levels"] == {"I": 1, "II": 1, "III": 1, "IV": 0} and lca["entry_share"] == 67
    assert lca["median_wage"] == 120000  # 120k/yr, $80/h = 166,400, $7,000/mo = 84,000
    assert (lca["new_hires"], lca["transfers"]) == (2, 1)
    assert lca["similar"]["count"] == 2 and lca["state"] == {"state": "GA", "count": 2}
    [y26, y25] = got["uscis"]
    assert y26 == {"fy": "2026", "new_ok": 1205, "new_no": 1, "transfer_ok": 4,
                   "continuing_ok": 15}  # fmt: skip
    assert y25["new_ok"] == 5 and y25["transfer_ok"] is None  # older files have no column
    assert got["cap_exempt"] == "" and len(got["caveats"]) == 4
    assert store.summary("Gotham State University")["cap_exempt"].startswith("Its name")
    assert store.summary("Initech") is None and store.summary("") is None
    assert "matched ACME INC" in h1b.text(got)


def test_explore_filter_and_matches(store: Any, tmp_path: Path) -> None:
    m = store.matches(["Acme", "Globex", "Initech", "Acme Soft"])
    assert m == {"Acme": (3, 1205), "Acme Soft": (1, 0)}  # Globex: no 2026 records
    s = explore.ListingStore(tmp_path / "explore.db")
    s.save([
        explore._finish(Listing(url=f"https://x.io/{n}", source="dice", title="Engineer",
                                company=co))
        for n, co in enumerate(["Acme", "Initech"])
    ])  # fmt: skip
    got = s.search(Filters(has_h1b=True), filed=m.keys())
    assert [r["company"] for r in got["items"]] == ["Acme"] and got["facets"]["has_h1b"] == 1
    s.close()
    assert h1b.state_of("Austin, TX") == "TX" and h1b.state_of("Remote") == ""


def test_board_panel_explore_and_import(board: Any, tmp_path: Path) -> None:  # noqa: F811
    b, c, _ = board
    b.app.run()
    job = b.app.store.list()[0]
    b.app.store.update(job.id, company="Acme", title="Software Engineer", location="Atlanta, GA")
    assert c.get(f"/api/jobs/{job.id}")["h1b_ready"] is False
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    b.downloads = downloads
    assert c.get("/api/h1b")["waiting"] == []
    c.post("/api/h1b/import", {}, 404)
    lca_file(downloads)
    uscis_files(downloads)
    (downloads / "holiday.csv").write_text("x")
    assert len(c.get("/api/h1b")["waiting"]) == 3
    c.post("/api/h1b/import", {})
    b.tasks.wait()
    task = c.get("/api/state")["task"]
    assert task["state"] == "done", task["messages"]
    assert c.get("/api/h1b")["lca"] == 5
    d = c.get(f"/api/jobs/{job.id}")
    assert d["h1b_ready"] and d["h1b"]["lca"]["state"]["count"] == 2
    b.listings.save([explore._finish(Listing(url="https://x.io/9", source="dice",
                                             title="Engineer", company="Acme"))])  # fmt: skip
    got = c.post("/api/explore/search", {"has_h1b": True})
    assert got["has_h1b"] and got["items"][0]["h1b"] == {"lca": 3, "new_ok": 1205}


def test_cli(home: Path, tmp_path: Path, capsys: Any) -> None:
    f = lca_file(tmp_path)
    assert cli.main(["h1b", "import", str(f)]) == 0
    assert "5 certified H-1B LCAs (FY2026)" in capsys.readouterr().out
    assert cli.main(["h1b", "show", "Acme", "--title", "Data Analyst"]) == 0
    out = capsys.readouterr().out
    assert "FY2026 certified H-1B LCAs: 3" in out and "titles like 'Data Analyst': 1" in out
    assert cli.main(["h1b"]) == 0 and "5 certified H-1B LCAs" in capsys.readouterr().out
