"""Settings, read from ~/JobHunt/config.yaml (or $JOBHUNT_HOME/config.yaml)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, fields
from importlib import resources
from pathlib import Path

import yaml


def home() -> Path:
    return Path(os.environ.get("JOBHUNT_HOME", "~/JobHunt")).expanduser()


@dataclass(slots=True)
class Config:
    search_terms: list[str] = field(default_factory=list)
    locations: list[str] = field(default_factory=lambda: ["United States"])
    remote_only: bool = False
    job_type: str = ""  # "" any, or: contract, fulltime, parttime, temporary, internship
    sites: list[str] = field(default_factory=lambda: ["indeed", "linkedin"])
    country: str = "usa"
    hours_old: int = 72
    results_per_search: int = 25
    companies: list[str] = field(default_factory=list)  # e.g. "greenhouse:gitlab"
    company_keywords: list[str] = field(default_factory=list)
    exclude_title_words: list[str] = field(default_factory=list)
    exclude_companies: list[str] = field(default_factory=list)
    min_salary: float = 0
    about_me: str = ""
    min_fit_to_tailor: int = 70
    min_ats_to_apply: int = 0  # jobhunt apply refuses a job whose ATS match is below this
    apply_on: str = "all"  # which ATS match min_ats_to_apply checks: "all" or "required"
    max_tailor_per_run: int = 10
    resume_max_pages: int = 2  # tailored resumes never run longer than this
    resume_mode: str = "honest"  # honest: tailor the best fits by itself; off: only when asked
    model: str = "sonnet"
    root: Path = field(default_factory=home)

    # --- where things live ----------------------------------------------------------
    @property
    def db_path(self) -> Path:
        return self.root / "jobs.db"

    @property
    def sheet_path(self) -> Path:
        return self.root / "Job Tracker.xlsx"

    @property
    def resume_json(self) -> Path:
        return self.root / "resume" / "resume.json"

    @property
    def tailored_dir(self) -> Path:
        return self.root / "tailored"


PORTALS = (
    "greenhouse", "lever", "ashby", "workable", "smartrecruiters", "paylocity", "cats", "workday",
    "sitemap",
)  # fmt: skip
# What the id after "portal:" looks like, for each hiring system.
PORTAL_IDS = {
    "paylocity": r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    "cats": r"[a-z0-9-]+/\d+",
    "workday": r"[a-z0-9_-]+/wd\d+/[a-z0-9_.-]+",
    "sitemap": r"[a-z0-9-]+(\.[a-z0-9-]+)+(/[a-z0-9_.~-]+)*",  # a careers site: host[/path]
}
SLUG_ID = r"[a-z0-9_.-]+"
RESUME_MODES = ("honest", "off")  # there is no other mode: tailoring never invents anything
# Job sites a saved search can use: JobSpy's (no login) and Dice (its public results page).
SITES = ("indeed", "linkedin", "glassdoor", "dice", "zip_recruiter", "google")
JOB_TYPES = ("", "contract", "fulltime", "parttime", "temporary", "internship")


class ConfigError(Exception):
    pass


def example_text() -> str:
    return resources.files("jobhunt").joinpath("config.example.yaml").read_text()


def init_home(root: Path | None = None) -> Path:
    """Create the data folder and an example config. Never overwrites."""
    root = root or home()
    for sub in ("", "resume", "tailored"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)  # resumes and contacts are personal
    cfg = root / "config.yaml"
    if not cfg.exists():
        cfg.write_text(example_text())
    return cfg


def load(root: Path | None = None) -> Config:
    root = root or home()
    path = root / "config.yaml"
    if not path.exists():
        raise ConfigError(f"No settings yet. Run: jobhunt init  (creates {path})")
    raw = yaml.safe_load(path.read_text()) or {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{path} must be a YAML mapping")
    known = {f.name for f in fields(Config)} - {"root"}
    unknown = sorted(set(raw) - known)
    if unknown:
        raise ConfigError(f"Unknown settings in {path}: {', '.join(unknown)}")
    cfg = Config(root=root, **{k: v for k, v in raw.items() if v is not None})
    if not cfg.search_terms:
        raise ConfigError(f"Add at least one entry under search_terms in {path}")
    cfg.about_me = (cfg.about_me or "").strip()
    cfg.job_type = (cfg.job_type or "").strip().lower().replace("-", "").replace(" ", "")
    if cfg.apply_on not in ("all", "required"):
        raise ConfigError("apply_on must be 'all' or 'required'")
    cfg.companies = [str(c).strip().lower() for c in cfg.companies or []]
    for entry in cfg.companies:
        portal, _, slug = entry.partition(":")
        valid_slug = re.fullmatch(PORTAL_IDS.get(portal, SLUG_ID), slug)
        if portal not in PORTALS or not valid_slug:
            raise ConfigError(
                f"companies: '{entry}' should look like greenhouse:gitlab, lever:name, "
                "ashby:name, workable:name, smartrecruiters:name, paylocity:{guid}, "
                "cats:{sub}/{portal id}, workday:{tenant}/wd5/{site} (taken from the "
                "company's job-board link) or sitemap:careers.example.com (any careers site "
                "whose job pages have JobPosting records)"
            )
    if not 1 <= int(cfg.resume_max_pages) <= 8:
        raise ConfigError("resume_max_pages must be between 1 and 8")
    cfg.resume_max_pages = int(cfg.resume_max_pages)
    if cfg.resume_mode is False:  # YAML reads a bare `off` as false
        cfg.resume_mode = "off"
    cfg.resume_mode = str(cfg.resume_mode or "honest").strip().lower()
    if cfg.resume_mode not in RESUME_MODES:
        raise ConfigError(
            "resume_mode must be 'honest' or 'off'. There is no other mode: tailoring only "
            "ever uses facts from your master resume."
        )
    if cfg.job_type not in JOB_TYPES:
        raise ConfigError(
            f"job_type must be one of: {', '.join(t or '(empty)' for t in JOB_TYPES)}"
        )
    return cfg
