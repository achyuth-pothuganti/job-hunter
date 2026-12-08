"""What the "Fill application" helper puts into a job application form.

The Chrome extension (src/jobhunt/extension) asks the board for: your contact details (from
your master resume), your saved answers to common form questions, and the tailored resume for
this job. It fills the form; you check it and press Submit yourself. Nothing here submits.
"""

from __future__ import annotations

import base64
import json
import os
import re
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jobhunt.db import Job

# (key, label on the board, hint). Empty answers are never filled in.
ANSWER_FIELDS: list[tuple[str, str, str]] = [
    ("authorized_us", "Legally authorized to work in the US?", "Yes or No"),
    ("need_sponsorship", "Need visa sponsorship now or in the future?", "Yes or No"),
    ("work_authorization", "Work authorization / visa status", "e.g. US Citizen, Green Card, H-1B"),
    ("employment_types", "Contract types you accept", "e.g. C2C, W2, 1099"),
    ("hourly_rate", "Expected hourly rate", "e.g. 75"),
    ("salary", "Expected yearly salary (if a form insists)", "e.g. 150000"),
    ("years_experience", "Years of experience", "e.g. 12"),
    ("notice", "Notice period / available to start", "e.g. 2 weeks"),
    ("relocate", "Willing to relocate?", "Yes or No"),
    ("city", "City", ""),
    ("state", "State", "e.g. GA"),
    ("zip", "ZIP code", ""),
    ("country", "Country", "e.g. United States"),
    ("github", "GitHub link", ""),
    ("website", "Website / portfolio", ""),
]
ANSWER_KEYS = [k for k, _, _ in ANSWER_FIELDS]

# Helper switches, off unless you turn them on. LinkedIn's help center says it does not allow
# browser extensions that automate activity on its site and that accounts can be restricted
# for it, so filling LinkedIn Easy Apply (inside your signed-in LinkedIn) is off by default.
# The company's own application (Greenhouse, Lever, Workday...) is filled as usual.
OPTIONS: dict[str, bool] = {"linkedin_easy_apply": False}


def answers_path(root: Path) -> Path:
    return root / "answers.json"


def load_answers(root: Path) -> dict[str, str]:
    try:
        saved = json.loads(answers_path(root).read_text())
    except (OSError, ValueError):
        saved = {}
    return {k: str(saved.get(k) or "") for k in ANSWER_KEYS}


def options_path(root: Path) -> Path:
    return root / "helper.json"


def load_options(root: Path) -> dict[str, bool]:
    try:
        saved = json.loads(options_path(root).read_text())
    except (OSError, ValueError):
        saved = {}
    return {k: bool(saved.get(k, v)) if isinstance(saved, dict) else v for k, v in OPTIONS.items()}


def save_options(root: Path, values: dict[str, Any]) -> dict[str, bool]:
    options = load_options(root) | {k: bool(values[k]) for k in OPTIONS if k in values}
    _write_private(options_path(root), options)
    return options


def _write_private(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    tmp.replace(path)


def save_answers(root: Path, values: dict[str, Any]) -> dict[str, str]:
    answers = {k: " ".join(str(values.get(k) or "").split())[:200] for k in ANSWER_KEYS}
    _write_private(answers_path(root), answers)
    return answers


def profile(master: dict[str, Any]) -> dict[str, str]:
    """Contact details as forms ask for them."""
    name = " ".join(str(master.get("name") or "").split())
    if name.isupper():
        name = name.title()
    first, _, last = name.partition(" ")
    links = [str(x) for x in master.get("links") or []]

    def link(pattern: str) -> str:
        for x in links:
            if re.search(pattern, x, re.I):
                return x if x.startswith("http") else f"https://{x}"
        return ""

    return {
        "full_name": name,
        "first_name": first,
        "last_name": last,
        "email": str(master.get("email") or ""),
        "phone": str(master.get("phone") or ""),
        "linkedin": link(r"linkedin\.com"),
        "github": link(r"github\.com"),
        "location": str(master.get("location") or ""),
    }


_IDS = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|\d{6,}", re.I)


def _ids(url: str) -> set[str]:
    return {m.lower() for m in _IDS.findall(url or "")}


_LOCALE = re.compile(r"^/[a-z]{2}-[A-Z]{2}(?=/)")
_APPLY_TAIL = re.compile(r"/apply(/.*)?$")


def _page_key(url: str) -> tuple[str, str]:
    """(host, path) the way a job's own page and its application compare. On Workday the
    application is the posting's address plus /apply/..., sometimes with a language in
    front (/en-US/Careers/job/.../apply/applyManually)."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    path = parts.path.rstrip("/")
    if re.search(r"(^|\.)(myworkdayjobs|myworkdaysite)\.com$", host):
        path = _APPLY_TAIL.sub("", _LOCALE.sub("", path)).rstrip("/")
    return host, path


def match_job(jobs: list[Job], urls: list[str]) -> Job | None:
    """The job whose posting this application page belongs to: same link, or the same job
    id in the address (Dice's apply pages reuse the job-detail id)."""
    wanted = [_page_key(u) for u in urls if u]
    for job in jobs:
        links = [_page_key(x) for x in (job.url, job.url_direct or "") if x]
        if any(here == there for here in wanted for there in links):
            return job
    raw = [u for u in urls if u]
    for job in jobs:
        ids = _ids(job.url) | _ids(job.url_direct or "")
        if ids and any(ids & _ids(u) for u in raw):
            return job
    return None


def resume_file(job: Job, master: dict[str, Any], tailored_dir: Path) -> dict[str, str]:
    """The tailored resume, named the way a recruiter expects ('Jane Doe Resume.docx')."""
    if not job.resume_path:
        raise FileNotFoundError(f"No tailored resume for #{job.id} yet: tailor it first.")
    path = Path(job.resume_path).resolve()
    if not path.is_relative_to(tailored_dir.resolve()) or not path.exists():
        raise FileNotFoundError(f"The resume for #{job.id} isn't there any more: re-tailor it.")
    name = profile(master)["full_name"] or "Resume"
    safe = re.sub(r"[^A-Za-z0-9 .-]+", "", name).strip() or "Resume"
    return {
        "name": f"{safe} Resume.docx",
        "type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "base64": base64.b64encode(path.read_bytes()).decode(),
    }


def extension_dir(root: Path) -> Path:
    return root / "chrome-extension"


def write_extension(root: Path, origin: str, key: str) -> Path:
    """Copy the extension next to your data, with this board's address and key, so Chrome
    can load it ('Load unpacked'). The key stays on your Mac, readable only by you."""
    out = extension_dir(root)
    out.mkdir(parents=True, exist_ok=True)
    src = resources.files("jobhunt").joinpath("extension")
    for item in src.iterdir():
        if item.is_file() and item.name.endswith((".js", ".json", ".png", ".html")):
            (out / item.name).write_bytes(item.read_bytes())
    config = out / "config.js"
    fd = os.open(config, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(f"const JOBHUNT = {json.dumps({'origin': origin, 'key': key})};\n")
    os.chmod(out, 0o700)
    return out
