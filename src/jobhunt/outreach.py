"""Short, honest messages to people you know at a company, for you to edit and send.

The first message asks for advice or a short chat, not a referral: someone who barely knows
you has nothing to vouch for yet. A draft uses only facts from your resume and the posting,
plus a line you write in your own words; it never invents shared history, interest in the
person's work or skills you don't have. Job Hunter never sends anything, never looks anyone
up and never guesses email addresses: you copy the draft into LinkedIn or your mail app.
"Draft with Claude" sends Claude your resume, the posting, the person's position and what you
typed, never the person's name (a placeholder is swapped for it here).
"""

from __future__ import annotations

import re
from typing import Any

from jobhunt import resume
from jobhunt.db import Job
from jobhunt.llm import Ask

NAME = "[NAME]"  # Claude never sees your contact's name: it is put in on this Mac
MAX_WORDS = 130  # a first message people actually read: about 100 words
DRAFT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "subject": {"type": "string"},
        "body": {"type": "string"},
    },
    "required": ["subject", "body"],
    "additionalProperties": False,
}


def _first(name: str) -> str:
    return (name or "").split()[0] if (name or "").split() else "there"


def _clean(text: str, limit: int = 300) -> str:
    return " ".join(str(text or "").split())[:limit]


def plain(
    job: Job, person: dict[str, Any], *, how: str = "", own: str = "", me: str = ""
) -> dict[str, str]:
    """A plain draft, no AI: only the job record and what you typed."""
    company = job.company or "your company"
    how, own = _clean(how), _clean(own)
    lines = [f"Hi {_first(person.get('name', ''))},", ""]
    intro = f"We're connected through {how}. " if how else ""
    lines.append(
        f"{intro}I'm applying for the {job.title} role at {company}, and I'd value your view "
        "of the team before I do."
    )
    if own:
        lines.append(own)
    lines += [
        "Would you have 15 minutes for a quick chat in the next couple of weeks? "
        "No worries at all if not.",
        "",
        f"Thanks,\n{me}".rstrip(),
    ]
    return {"subject": f"Quick question about {company}", "body": "\n".join(lines).strip()}


def nudge(entry: dict[str, Any], me: str = "") -> str:
    """The one follow-up Today suggests, a week after a message with no reply."""
    about = f" about {entry['company']}" if entry.get("company") else ""
    return (
        f"Hi {_first(entry.get('name', ''))}, just bringing my note{about} back to the top in "
        "case it got buried. Totally fine if now isn't a good time.\n\n"
        f"Thanks,\n{me}"
    ).strip()


def prompt(
    job: Job, person: dict[str, Any], master: dict[str, Any], *, how: str, own: str, me: str
) -> str:
    return f"""Write a short first message from a job seeker to someone they know at a company.

Rules (follow every one):
- About 100 words, never more than {MAX_WORDS - 20}. Plain, warm, specific; no flattery.
- Ask for advice or a 15-minute chat about the team or role. Do NOT ask for a referral.
- Use only facts found in the resume and posting below. Never invent experience, skills,
  shared history, mutual friends, or interest in the person's own work.
- Mention at most two real, relevant facts from the resume that match the posting.
- If "how we know each other" is given, use it as written; otherwise don't claim a connection
  beyond being connected on LinkedIn.
- If "in my own words" is given, include that sentence exactly as written.
- Sign off with the sender's name. No subject-line clichés, no emojis, no em dashes.

Sender: {me or "(no name given)"}
Recipient: {NAME} (write exactly {NAME} where their first name goes), \
{_clean(person.get("position", ""), 120) or "position not given"}
How we know each other: {_clean(how) or "(not given)"}
In my own words: {_clean(own) or "(not given)"}

Job: {job.title} at {job.company or "(company not given)"}
Posting (start):
{(job.description or "")[:3000]}

Sender's resume:
{resume.to_text(master)[:6000]}
"""


def draft(
    ask: Ask,
    job: Job,
    person: dict[str, Any],
    master: dict[str, Any],
    *,
    how: str = "",
    own: str = "",
    me: str = "",
) -> dict[str, Any]:
    """Claude's draft, checked: your own line is kept word for word, and a draft that
    runs long says so."""
    got = ask(prompt(job, person, master, how=how, own=own, me=me), DRAFT_SCHEMA)
    first = _first(person.get("name", ""))
    body = str(got.get("body") or "").replace(NAME, first).strip()
    subject = _clean(str(got.get("subject") or "").replace(NAME, first), 120)
    if not body:
        return plain(job, person, how=how, own=own, me=me) | {"note": "Claude gave no draft."}
    own = _clean(own)
    if own and own not in " ".join(body.split()):
        parts = body.rsplit("\n\n", 1)  # before the sign-off
        body = f"{parts[0]}\n\n{own}\n\n{parts[1]}" if len(parts) == 2 else f"{body}\n\n{own}"
    words = len(re.findall(r"\S+", body))
    note = f"It's {words} words: shorter is more likely to be read." if words > MAX_WORDS else ""
    return {"subject": subject or f"Quick question about {job.company}", "body": body, "note": note}
