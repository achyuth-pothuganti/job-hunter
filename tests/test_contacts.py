"""People you know: LinkedIn's Connections.csv (downloaded by you), matched by company."""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any

import pytest
from test_web import board  # noqa: F401  (fixture)

from jobhunt import cli, contacts, explore
from jobhunt.explore import Filters, Listing

# Made-up people, in the layout of LinkedIn's export (its notes on top).
EXPORT = """﻿Notes:
"When exporting your connection data, you may notice that some of the email addresses are missing."

First Name,Last Name,URL,Email Address,Company,Position,Connected On
Ada,Byron,https://www.linkedin.com/in/ada-example,,"Acme Data, Inc.",Staff Engineer,01 Mar 2024
Grace,Hopper,https://www.linkedin.com/in/gh,gh@example.com,Palantir Technologies,Recruiter,2023
Alan,Turing,https://www.linkedin.com/in/alan-example,,AcmeData,Data Scientist,03 May 2022
Linus,T,https://www.linkedin.com/in/linus-example,,,,04 Jun 2021
,,https://www.linkedin.com/in/nobody,,Ghost,,05 Jul 2020
"""
REDUCED = """First Name,Last Name,URL,Connected On
Ada,Byron,https://www.linkedin.com/in/ada-example,01 Mar 2024
Ken,Thompson,https://www.linkedin.com/in/ken-example,06 Aug 2026
"""


@pytest.fixture
def store(tmp_path: Path) -> Any:
    s = contacts.ContactStore(tmp_path / "contacts.db")
    yield s
    s.close()


def test_parse_linkedin_export() -> None:
    people = contacts.parse(EXPORT)
    assert [p.name for p in people] == ["Ada Byron", "Grace Hopper", "Alan Turing", "Linus T"]
    assert people[0].company == "Acme Data, Inc." and people[1].email == "gh@example.com"
    with pytest.raises(ValueError, match=r"Connections\.csv"):
        contacts.parse("name,company\nx,y\n")


def test_match_by_company_name(store: Any, tmp_path: Path) -> None:
    report = store.add(contacts.parse(EXPORT))
    assert (report.read, report.with_company, report.added) == (4, 3, 4)
    assert (tmp_path / "contacts.db").stat().st_mode & 0o077 == 0
    got = store.at(["AcmeData", "Palantir", "Acme Corp", "Nobody Inc"])
    assert [p["name"] for p in got["AcmeData"]] == ["Ada Byron", "Alan Turing"]
    assert got["Palantir"][0]["position"] == "Recruiter"  # "Palantir Technologies"
    assert "Acme Corp" not in got and "Nobody Inc" not in got  # Acme Corp is not Acme Data
    assert contacts.summary(got["AcmeData"]) == (
        "Ada Byron (Staff Engineer), Alan Turing (Data Scientist)"
    )


def test_reduced_export_keeps_what_you_had(store: Any) -> None:
    store.add(contacts.parse(EXPORT))
    report = store.add(contacts.parse(REDUCED))
    assert report.updated == 1 and report.added == 1 and report.with_company == 0
    assert "no companies" in report.text()
    [ada] = store.at(["Acme Data"])["Acme Data"][:1]
    assert ada["name"] == "Ada Byron" and ada["position"] == "Staff Engineer"  # still there
    assert store.count() == {"contacts": 5, "with_company": 3}
    store.forget()
    assert store.count()["contacts"] == 0 and store.at(["Acme Data"]) == {}


def test_read_the_zip(tmp_path: Path) -> None:
    z = tmp_path / "Basic_LinkedInDataExport.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("Connections.csv", EXPORT)
    assert "Grace" in contacts.read_file(z)
    empty = tmp_path / "other.zip"
    with zipfile.ZipFile(empty, "w") as f:
        f.writestr("Messages.csv", "x")
    with pytest.raises(ValueError, match=r"No Connections\.csv"):
        contacts.read_file(empty)


def test_explore_filter_for_companies_you_know(tmp_path: Path) -> None:
    s = explore.ListingStore(tmp_path / "explore.db")
    s.save([
        explore._finish(Listing(url=f"https://x.io/{n}", source="dice", title="Engineer",
                                company=co, posted="2026-12-06"))
        for n, co in enumerate(["AcmeData", "Beta", "Palantir"])
    ], today="2026-12-07")  # fmt: skip
    got = s.search(Filters(know_someone=True), known=["AcmeData", "Palantir"])
    assert sorted(r["company"] for r in got["items"]) == ["AcmeData", "Palantir"]
    assert got["facets"]["know_someone"] == 2
    assert s.search(Filters(know_someone=True))["total"] == 0  # nobody known: none
    s.close()


def test_board_import_and_cards(board: Any) -> None:  # noqa: F811
    b, c, _ = board
    assert c.get("/api/contacts")["contacts"] == 0
    c.post("/api/contacts/import", {"text": "not a csv"}, 400)
    st = c.post("/api/contacts/import", {"text": EXPORT})
    assert st["with_company"] == 3 and "4 new" in st["report"]
    b.listings.save([
        explore._finish(Listing(url="https://x.io/1", source="dice", title="Engineer",
                                company="Acme Data", posted="2026-12-06")),
        explore._finish(Listing(url="https://x.io/2", source="dice", title="Engineer",
                                company="Beta", posted="2026-12-06")),
    ])  # fmt: skip
    got = c.post("/api/explore/search", {"know_someone": True})
    [acme] = got["items"]
    assert acme["company"] == "Acme Data" and acme["contacts_n"] == 2
    assert [p["name"] for p in acme["contacts"]] == ["Ada Byron", "Alan Turing"]
    everyone = c.post("/api/explore/search", {})
    beta = next(i for i in everyone["items"] if i["company"] == "Beta")
    assert "contacts" not in beta and everyone["facets"]["know_someone"] == 1
    b.app.run()  # a job on your board, at the test company
    job = b.app.store.list()[0]
    b.app.store.update(job.id, company="Palantir", ats=98, ats_required=98)
    state = c.get("/api/today")
    items = [i for k in ("ready", "almost", "tailor", "follow_up") for i in state[k]]
    assert any(i.get("contacts_n") == 1 for i in items if i["company"] == "Palantir"), items
    assert c.post("/api/contacts/forget", {})["contacts"] == 0


def test_cli_import(home: Path, tmp_path: Path, capsys: Any) -> None:
    f = tmp_path / "Connections.csv"
    f.write_text(EXPORT)
    assert cli.main(["contacts", "import", str(f)]) == 0
    out = capsys.readouterr().out
    assert "4 new" in out and "contacts.db" in out
    assert (home / "contacts.db").exists()


def test_store_sees_an_import_from_the_terminal(tmp_path: Path) -> None:
    board_side = contacts.ContactStore(tmp_path / "contacts.db")
    assert board_side.at(["Palantir"]) == {}
    terminal = contacts.ContactStore(tmp_path / "contacts.db")
    terminal.add(contacts.parse(EXPORT))
    terminal.close()
    assert board_side.at(["Palantir"])["Palantir"][0]["name"] == "Grace Hopper"
    board_side.close()
