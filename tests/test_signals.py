"""Staffing agencies and likely ghost jobs: plain rules, no AI."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest

from jobhunt import explore, signals, today
from jobhunt.db import Job
from jobhunt.explore import Filters, Listing

TODAY = date(2026, 12, 7)


def item(n: int, **kw: Any) -> Listing:
    base: dict[str, Any] = {
        "url": f"https://jobs.example.com/{n}",
        "source": "dice",
        "title": f"Engineer {n}",
        "company": f"Co {n}",
        "posted": "2026-12-06",
    }
    return explore._finish(Listing(**(base | kw)))


@pytest.fixture
def store(tmp_path: Path) -> Any:
    s = explore.ListingStore(tmp_path / "explore.db")
    yield s
    s.close()


def test_agency_signals() -> None:
    a = signals.Agencies(["TEKsystems", "Insight Global Inc."])
    assert "CATS" in a.reason("https://devselect.catsone.com/careers/1/jobs/2", "DevSelect", "")
    assert "known-agencies" in a.reason("https://x.io/1", "Insight Global", "")
    assert "known-agencies" in a.reason("https://x.io/1", "TEKsystems, Inc.", "")
    assert "staffing or consulting" in a.reason("https://x.io/1", "Bright Staffing LLC", "")
    assert "our client" in a.reason(
        "https://x.io/1", "Acme", "We are hiring on behalf of our client."
    )
    recruiter = "C2C or W2. USC/GC only. Rate: $70/hr. Duration: 12 months."
    assert "recruiter text" in a.reason("https://x.io/1", "Acme", recruiter)
    assert a.reason("https://x.io/1", "Acme", "We build tools for our clients. W2 only.") == ""


def test_known_agencies_file_is_yours(tmp_path: Path) -> None:
    names = signals.load_agencies(tmp_path)
    assert "Robert Half" in names and "TEKsystems" in names
    path = signals.agencies_path(tmp_path)
    assert path.read_text().startswith("# Staffing agencies")
    path.write_text("# mine\nAcme Talent\n")
    assert signals.load_agencies(tmp_path) == ["Acme Talent"]


def test_agency_filter_and_badge(store: Any) -> None:
    store.save([
        item(1, company="Acme"),
        item(2, company="Robert Half"),
        item(3, company="Beta", url="https://acme.catsone.com/careers/1/jobs/9", source="portals"),
    ], today="2026-12-07")  # fmt: skip
    store.use_agencies(["Robert Half"])
    got = store.search(Filters(), today=TODAY)
    reasons = {r["company"]: r["agency"] for r in got["items"]}
    assert reasons["Acme"] == "" and reasons["Robert Half"] and reasons["Beta"]
    assert got["facets"]["hide_agency"] == 1
    hidden = store.search(Filters(hide_agency=True), today=TODAY)
    assert [r["company"] for r in hidden["items"]] == ["Acme"]
    store.use_agencies([])  # an edited list marks every listing again
    assert store.search(Filters(hide_agency=True), today=TODAY)["total"] == 2


def test_ghost_flags(store: Any) -> None:
    store.save([
        item(1, title="Python Developer"),
        item(2, title="Software Engineer - Talent Pool"),
        item(3, title="Data Engineer", posted="2026-09-01"),  # posted 97 days ago
    ], today="2026-12-07")  # fmt: skip
    got = {r["title"]: r["ghost"] for r in store.search(Filters(), today=TODAY)["items"]}
    assert got == {"Python Developer": [], "Software Engineer - Talent Pool":
                   ["Possibly evergreen"], "Data Engineer": ["Old"]}  # fmt: skip
    hidden = store.search(Filters(hide_ghost=True), today=TODAY)
    assert [r["title"] for r in hidden["items"]] == ["Python Developer"]
    assert hidden["facets"]["hide_ghost"] == 1


def test_open_in_explore_for_45_days_is_old(store: Any) -> None:
    store.save([item(1, posted="")], today="2026-10-01")
    for day in ("2026-10-15", "2026-10-29", "2026-11-12", "2026-11-26", "2026-12-07"):
        store.save([item(1, posted="")], today=day)  # seen every refresh, never gone
    [row] = store.search(Filters(), today=TODAY)["items"]
    assert row["ghost"] == ["Old"]


def test_reposted_after_being_gone(store: Any) -> None:
    first = item(1, title="Backend Engineer", company="Acme", posted="2026-11-01")
    store.save([first], today="2026-11-01")
    assert store.search(Filters(), today=date(2026, 11, 1))["items"][0]["ghost"] == []
    # Gone for five weeks, then back with a new link and date (matched to the same job).
    back = item(2, title="Backend Engineer", company="Acme", posted="2026-12-05")
    store.save([back], today="2026-12-05")
    [row] = store.search(Filters(), today=TODAY)["items"]
    assert row["ghost"] == ["Reposted"]
    assert store.history_flag("Acme", "Backend Engineer")
    # Seen again the next day (not gone): no new repost counted, still flagged.
    store.save([back], today="2026-12-06")
    assert store.search(Filters(), today=TODAY)["items"][0]["ghost"] == ["Reposted"]


def test_on_several_company_boards_is_reposted(store: Any) -> None:
    store.save([
        item(1, url="https://boards.greenhouse.io/acme/jobs/1", source="portals",
             title="Platform Engineer", company="Acme"),
        item(2, url="https://jobs.lever.co/acme/2", source="portals",
             title="Platform Engineer", company="Acme"),
        item(3, url="https://www.indeed.com/viewjob?jk=3", source="indeed",
             title="SRE", company="Beta"),
        item(4, url="https://boards.greenhouse.io/beta/jobs/4", source="portals",
             title="SRE", company="Beta"),  # a job board's copy is not a second board
    ], today="2026-12-07")  # fmt: skip
    assert store.history_flag("Acme", "Platform Engineer")
    assert not store.history_flag("Beta", "SRE")


def test_today_shows_the_flags(store: Any) -> None:
    store.save([item(1, title="Go Developer", company="Acme", posted="2026-11-01")],
               today="2026-11-01")  # fmt: skip
    store.save([item(2, title="Go Developer", company="Acme", posted="2026-12-04")],
               today="2026-12-04")  # fmt: skip
    job = Job(url="https://jobs.example.com/2", title="Go Developer", company="Acme",
              date_posted="2026-12-04", found="2026-12-04")  # fmt: skip
    assert today._flags(job, store, TODAY) == ["Reposted"]
    pool = Job(url="u", title="Future Opportunities", company="Zeta",
               date_posted="2026-09-01", found="2026-12-01")  # fmt: skip
    assert today._flags(pool, store, TODAY) == ["Old", "Possibly evergreen"]
    assert today._flags(pool, None, TODAY) == ["Old", "Possibly evergreen"]


@pytest.mark.parametrize(
    ("text", "tags"),
    [
        ("We are unable to sponsor H-1B visas for this role.", ["no-sponsor"]),
        ("Must be authorized to work in the US without sponsorship.", ["no-sponsor"]),
        ("Visa sponsorship is not available for this position.", ["no-sponsor"]),
        ("We do not provide sponsorship now or in the future.", ["no-sponsor"]),
        ("No H1B, no OPT. W2 only.", ["no-sponsor"]),
        ("Must be a U.S. citizen due to contract requirements.", ["citizens"]),
        ("USC/GC only", ["citizens"]),
        ("Active Secret clearance required.", ["clearance"]),
        ("Ability to obtain and maintain a DoD security clearance.", ["clearance"]),
        ("TS/SCI with polygraph", ["clearance"]),
        ("U.S. Citizenship required. Active Top Secret clearance.", ["citizens", "clearance"]),
        ("Visa sponsorship is available for exceptional candidates.", ["sponsors"]),
        (
            "Visa sponsorship: We do sponsor visas! However, we aren't able to successfully "
            "sponsor visas for every role and every candidate.",
            ["sponsors"],
        ),
        # a "no" wins over a "yes" in the same posting
        (
            "Sponsorship is available for some teams. We cannot sponsor visas for this role.",
            ["no-sponsor"],
        ),
        # nothing said, or only things that aren't about this job
        ("Great culture. Python and Django. Remote in the US.", []),
        ("We do not discriminate on the basis of citizenship or immigration status.", []),
        ("Will you now or in the future require sponsorship?", []),
        ("Our secret sauce is top secret.", []),
        ("No visa required for this conference.", []),
    ],
)
def test_visa_rules(text: str, tags: list[str]) -> None:
    got, note = signals.visa("Engineer", text)
    assert got == tags
    assert bool(note) == bool(tags)  # the words it says it in, to check


def test_visa_filter_and_chips(store: Any) -> None:
    store.save([
        item(1, company="Open", description="Python role. Visa sponsorship is available."),
        item(2, company="Nope", description="We are unable to sponsor visas."),
        item(3, company="Gov", description="Must be a U.S. citizen. TS/SCI required."),
        item(4, company="Quiet", description="Python role."),
    ], today="2026-12-07")  # fmt: skip
    got = store.search(Filters(), today=TODAY)
    visa = {r["company"]: r["visa"] for r in got["items"]}
    assert visa == {"Open": ["sponsors"], "Nope": ["no-sponsor"],
                    "Gov": ["citizens", "clearance"], "Quiet": []}  # fmt: skip
    note = next(r["visa_note"] for r in got["items"] if r["company"] == "Nope")
    assert "unable to sponsor" in note
    assert got["facets"]["hide_no_sponsor"] == 2 and got["facets"]["sponsors"] == 1
    kept = store.search(Filters(hide_no_sponsor=True), today=TODAY)
    assert sorted(r["company"] for r in kept["items"]) == ["Open", "Quiet"]
    assert [r["company"] for r in store.search(Filters(sponsors=True), today=TODAY)["items"]] == [
        "Open"
    ]
    assert Filters.from_dict({"hide_no_sponsor": True, "sponsors": 1}).sponsors is True


def test_fuller_text_updates_the_visa_flag(store: Any) -> None:
    store.save([item(1, company="Acme")], today="2026-12-06")  # a list without text
    store.save([item(1, company="Acme", description="We cannot sponsor H-1B visas.")],
               today="2026-12-07")  # its detail page, read later  # fmt: skip
    [row] = store.search(Filters(), today=TODAY)["items"]
    assert row["visa"] == ["no-sponsor"]


def test_older_files_get_visa_flags(tmp_path: Path) -> None:
    s = explore.ListingStore(tmp_path / "explore.db")
    s.save([item(1, description="US citizens only.")], today="2026-12-07")
    with s._conn as c:  # as an older version left it
        c.execute("UPDATE listings SET visa = ' ', visa_note = ''")
        c.execute("UPDATE meta SET value = '3' WHERE key = 'search_version'")
    s.close()
    again = explore.ListingStore(tmp_path / "explore.db")
    [row] = again.search(Filters(), today=TODAY)["items"]
    assert row["visa"] == ["citizens"]
    again.close()


def test_today_shows_visa_flags(store: Any) -> None:
    job = Job(url="u", title="Engineer", company="Gov", date_posted="2026-12-06",
              found="2026-12-06", description="Must be a U.S. citizen.")  # fmt: skip
    assert today._flags(job, store, TODAY) == ["US citizens only"]
    friendly = Job(url="v", title="Engineer", company="Open", date_posted="2026-12-06",
                   found="2026-12-06", description="Visa sponsorship is available.")  # fmt: skip
    assert today._flags(friendly, store, TODAY) == []  # only the blocking ones warn
