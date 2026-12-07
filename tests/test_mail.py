"""Gmail job sync: read-only IMAP, candidates picked without AI, suggestions you accept."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeAsk
from test_explore import Web
from test_web import board  # noqa: F401  (fixture)

from jobhunt import daily, mail
from jobhunt.posting import board_job_link

PASSWORD = "abcd efgh ijkl mnop"
SECRET = "SECRET-BODY-PHRASE"  # in every body: must never reach mail.db
TODAY = date.today()


def raw(sender: str, subject: str, day: date, text: str = "", html: str = "") -> bytes:
    m = EmailMessage()
    m["From"] = sender
    m["To"] = "sam@example.com"
    m["Subject"] = subject
    m["Date"] = format_datetime(datetime(day.year, day.month, day.day, 9, 30))
    m["Message-ID"] = f"<{abs(hash((sender, subject)))}@mail.test>"
    m.set_content(f"{text}\n{SECRET}")
    if html:
        m.add_alternative(f"<html><body>{html}<p>{SECRET}</p></body></html>", subtype="html")
    return bytes(m)


LI_ALERT = (
    '<a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=x">Python Developer'
    "</a> Acme Data · United States (Remote)<br>"
    '<a href="https://www.linkedin.com/comm/jobs/view/4012345679/?refId=y">Senior Go Engineer</a>'
    '<a href="https://www.linkedin.com/comm/jobs/view/4012345678/">View job</a>'
    '<a href="https://www.linkedin.com/comm/jobs/search">See all jobs</a>'
)


def inbox() -> dict[int, tuple[date, bytes]]:
    d = TODAY - timedelta(days=1)
    return {
        1: (d, raw("Acme Recruiting <no-reply@greenhouse.io>", "Interview with Acme",
                   d, "Hi Sam, can we talk Tuesday about the Backend Engineer role?")),
        2: (d, raw("The Weekly <news@newsletter.test>", "Ten tips for spring", d, "News")),
        3: (d, raw("LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>",
                   "Python developer: 2 new jobs", d, html=LI_ALERT)),
        4: (d, raw("Hiring <careers@zeta.test>", "Your application to Zeta: next steps",
                   d, "Could you do a phone screen this week?")),
        5: (TODAY - timedelta(days=30), raw("Old <x@greenhouse.io>", "Old application", d)),
    }  # fmt: skip


class FakeIMAP:
    """A tiny Gmail: answers EXAMINE, UID SEARCH SINCE and UID FETCH; records the rest."""

    def __init__(self, box: dict[int, tuple[date, bytes]]) -> None:
        self.box = box
        self.calls: list[tuple[Any, ...]] = []
        self.password_ok = True

    def login(self, user: str, password: str) -> Any:
        self.calls.append(("LOGIN", user))
        if not self.password_ok:
            import imaplib

            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")
        return "OK", [b"ok"]

    def select(self, mailbox: str = "INBOX", readonly: bool = False) -> Any:
        self.calls.append(("SELECT", mailbox, readonly))
        assert readonly, "the mailbox must be opened read-only (EXAMINE)"
        return "OK", [str(len(self.box)).encode()]

    def uid(self, command: str, *args: str) -> Any:
        self.calls.append(("UID", command, *args))
        if command == "SEARCH":
            since = datetime.strptime(args[-1], "%d-%b-%Y").date()
            return "OK", [" ".join(str(u) for u, (d, _) in self.box.items() if d >= since).encode()]
        if command == "FETCH":
            out: list[Any] = []
            for u in args[0].split(","):
                body = self.box[int(u)][1]
                if "HEADER.FIELDS" in args[1]:
                    body = body.split(b"\n\n", 1)[0] + b"\n\n"
                out += [(f"{u} (UID {u} BODY[] {{{len(body)}}}".encode(), body), b")"]
            return "OK", out
        raise AssertionError(f"unexpected IMAP command {command}")

    def logout(self) -> Any:
        self.calls.append(("LOGOUT",))
        return "BYE", []

    def commands(self) -> set[str]:
        return {c[1] if c[0] == "UID" else c[0] for c in self.calls}

    def fetched_bodies(self) -> set[int]:
        return {int(c[2]) for c in self.calls if c[:2] == ("UID", "FETCH") and "<0." in c[3]}


class MailAsk(FakeAsk):
    """Sorts emails by their subject, like Claude would."""

    def __init__(self, job_id: int | None = None) -> None:
        super().__init__()
        self.job_id = job_id
        self.mail_prompts: list[str] = []

    def __call__(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        if schema is not mail.CLASSIFY_SCHEMA:
            return super().__call__(prompt, schema)
        self.mail_prompts.append(prompt)
        out = []
        for n, subject in re.findall(r"^\[(\d+)\] From:.*\nDate:.*\nSubject: (.*)$", prompt, re.M):
            if "Interview" in subject:
                out.append(
                    {
                        "n": int(n),
                        "kind": "interview",
                        "job_id": self.job_id,
                        "reason": "asks for a call Tuesday",
                    }
                )
            elif "Zeta" in subject:
                out.append(
                    {"n": int(n), "kind": "interview", "job_id": None, "reason": "phone screen"}
                )
            else:
                out.append({"n": int(n), "kind": "unrelated", "job_id": 999, "reason": ""})
        return {"emails": out}  # fmt: skip


def test_password_is_private_and_never_shown(home: Path) -> None:
    with pytest.raises(ValueError, match="16 letters"):
        mail.save_settings(home, "sam@gmail.com", "hunter2!")
    with pytest.raises(ValueError, match="address"):
        mail.save_settings(home, "sam", PASSWORD)
    mail.save_settings(home, "Sam@Gmail.com", PASSWORD)
    path = mail.settings_path(home)
    assert path.stat().st_mode & 0o077 == 0
    assert mail.load_settings(home).app_password == "abcdefghijklmnop"
    shown = mail.public(home)
    assert shown["ready"] and shown["address"] == "sam@gmail.com"
    assert "abcd" not in str(shown)
    mail.save_settings(home, "sam@gmail.com", "")  # empty box keeps the saved password
    assert mail.load_settings(home).ready
    mail.forget(home)
    assert not path.exists() and not mail.public(home)["ready"]


def test_read_only_mailbox_refuses_changes() -> None:
    box = mail.ReadOnlyMailbox(FakeIMAP({}))
    for command in ("STORE", "COPY", "MOVE", "EXPUNGE", "APPEND"):
        with pytest.raises(mail.MailError, match="Refused"):
            box._uid(command, "1", "+FLAGS", "(\\Deleted)")
    with pytest.raises(mail.MailError, match="PEEK"):
        box._uid("FETCH", "1", "(BODY[])")


def test_board_job_links() -> None:
    assert (
        board_job_link("https://www.linkedin.com/comm/jobs/view/4012345678/?trk=a")
        == "https://www.linkedin.com/jobs/view/4012345678"
    )
    uuid = "0b5c6f2e-1d2a-4b8e-9c3f-0a1b2c3d4e5f"
    assert board_job_link(f"https://www.dice.com/job-detail/{uuid}?utm=x") == (
        f"https://www.dice.com/job-detail/{uuid}"
    )
    assert board_job_link("https://www.indeed.com/rc/clk?jk=0123456789abcdef&from=ja") == (
        "https://www.indeed.com/viewjob?jk=0123456789abcdef"
    )
    assert board_job_link("https://www.linkedin.com/comm/jobs/search") is None


def test_check_suggests_and_never_changes_a_job(board: Any) -> None:  # noqa: F811
    b, c, _ = board
    b.app.run()
    [job] = b.app.store.list()
    before = job.status
    ask = MailAsk(job_id=job.id)
    b.app.ask = ask
    fake = FakeIMAP(inbox())
    mail.save_settings(b.cfg.root, "sam@gmail.com", PASSWORD)

    report = mail.check(b.app, b.listings, connect=lambda: fake)
    assert fake.commands() == {"LOGIN", "SELECT", "SEARCH", "FETCH", "LOGOUT"}
    since = next(c for c in fake.calls if c[:2] == ("UID", "SEARCH"))[-1]
    assert since == (TODAY - timedelta(days=14)).strftime("%d-%b-%Y")
    assert fake.fetched_bodies() == {1, 3, 4}  # the newsletter's text is never read
    [prompt] = ask.mail_prompts
    assert "Interview with Acme" in prompt and "Ten tips" not in prompt
    assert "jobalerts" not in prompt  # alerts need no AI
    assert report.candidates == 3 and report.suggestions == 2
    assert b.app.require(job.id).status == before  # nothing changed by itself

    # Alert links went into Explore; the senior one is flagged by the title rules.
    alerts = [r for r in b.listings.rows() if r["source"] == "alerts"]
    assert "senior" in b.cfg.exclude_title_words
    assert [(r["url"], r["title"]) for r in alerts if not r["excluded"]] == [
        ("https://www.linkedin.com/jobs/view/4012345678", "Python Developer")
    ]
    assert [r["title"] for r in alerts if r["excluded"]] == ["Senior Go Engineer"]

    # Only id, date, sender, subject and the suggestion are kept.
    assert SECRET.encode() not in (b.cfg.root / "mail.db").read_bytes()
    assert (b.cfg.root / "mail.db").stat().st_mode & 0o077 == 0

    t = c.get("/api/today")["suggestions"]
    first, second = t
    day = TODAY - timedelta(days=1)
    assert first["text"] == f"#{job.id} Acme: looks like an interview request ({day:%b} {day.day})"
    assert first["can_accept"] and first["status"] == "interviewing"
    assert "not matched" in second["text"] and not second["can_accept"]
    c.post(f"/api/suggestions/{second['id']}/accept", {}, 409)

    done = c.post(f"/api/suggestions/{first['id']}/accept", {})
    assert done["job"]["status"] == "interviewing"
    j = b.app.require(job.id)
    assert j.interviewed == TODAY.isoformat() and "Interview with Acme" in (j.notes or "")
    c.post(f"/api/suggestions/{first['id']}/accept", {}, 404)  # answered already
    assert c.post(f"/api/suggestions/{second['id']}/dismiss", {})["suggestions"] == []

    # Next check: only mail since the last one, and nothing is asked about twice.
    fake2 = FakeIMAP(inbox())
    mail.check(b.app, b.listings, connect=lambda: fake2)
    since = next(c for c in fake2.calls if c[:2] == ("UID", "SEARCH"))[-1]
    assert since == (TODAY - timedelta(days=1)).strftime("%d-%b-%Y")
    assert fake2.fetched_bodies() == set() and len(ask.mail_prompts) == 1


def test_wrong_password_and_no_password(board: Any) -> None:  # noqa: F811
    b, c, _ = board
    with pytest.raises(mail.MailError, match="isn't connected"):
        mail.check(b.app, b.listings, connect=lambda: FakeIMAP({}))
    c.post("/api/mail/check", {}, 409)
    mail.save_settings(b.cfg.root, "sam@gmail.com", PASSWORD)
    fake = FakeIMAP({})
    fake.password_ok = False
    with pytest.raises(mail.MailError, match="didn't accept"):
        mail.check(b.app, b.listings, connect=lambda: fake)


def test_board_settings_and_check_now(board: Any) -> None:  # noqa: F811
    b, c, _ = board
    assert c.get("/api/connections")["gmail"]["ready"] is False
    c.post("/api/mail", {"address": "sam@gmail.com", "app_password": "short"}, 400)
    shown = c.post("/api/mail", {"address": "sam@gmail.com", "app_password": PASSWORD})
    assert shown["ready"] and "abcd" not in str(shown) and "app_password" not in shown
    assert "abcd" not in str(c.get("/api/mail"))
    b.app.run()
    b.app.ask = MailAsk(job_id=b.app.store.list()[0].id)
    fake = FakeIMAP(inbox())
    b.mail_connect = lambda: fake
    b._ask_factory = lambda: b.app.ask
    c.post("/api/mail/check")
    b.tasks.wait()
    assert b.tasks.current.state == "done", b.tasks.current.messages
    assert "2 suggested update(s)" in " ".join(b.tasks.current.messages)
    assert c.get("/api/mail")["pending"] == 2
    assert c.post("/api/mail/forget")["ready"] is False


def test_morning_run_checks_mail(board: Any) -> None:  # noqa: F811
    b, _, _ = board
    mail.save_settings(b.cfg.root, "sam@gmail.com", PASSWORD)
    b.app.ask = MailAsk()
    fake = FakeIMAP(inbox())
    report = daily.run(b.app, b.listings, fetch=Web(), say=lambda _m: None,
                       mail_connect=lambda: fake)  # fmt: skip
    assert report.ok and "SEARCH" in fake.commands()
    assert any(line.startswith("Gmail:") for line in report.lines)
    # Without AI (--explore-only), mail isn't read.
    fake2 = FakeIMAP(inbox())
    daily.run(b.app, b.listings, find_jobs=False, fetch=Web(), say=lambda _m: None,
              mail_connect=lambda: fake2)  # fmt: skip
    assert fake2.calls == []
