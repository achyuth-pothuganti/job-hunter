"""Changing config.yaml from the board's Settings, safely.

Only the settings the page offers can be changed (anything else is refused by name). The
new file is checked with config.load before it replaces the old one, the old one is kept
as config.yaml.bak, and your comments stay where they were (ruamel.yaml round-trip).
"""

from __future__ import annotations

import io
import os
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from jobhunt import config


def _words(value: Any, *, most: int = 60, longest: int = 80) -> list[str]:
    if isinstance(value, str):
        value = value.replace("\n", ",").split(",")
    if not isinstance(value, list):
        raise ValueError("a list of words")
    out = list(dict.fromkeys(" ".join(str(v).split())[:longest] for v in value))
    out = [v for v in out if v]
    if len(out) > most:
        raise ValueError(f"at most {most} entries")
    return out


def _sites(value: Any) -> list[str]:
    picked = [v.lower() for v in _words(value, most=len(config.SITES))]
    unknown = [v for v in picked if v not in config.SITES]
    if unknown or not picked:
        raise ValueError("one or more of: " + ", ".join(config.SITES))
    return picked


def _flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    raise ValueError("true or false")


def _number(low: int, high: int) -> Callable[[Any], int]:
    def check(value: Any) -> int:
        if isinstance(value, bool) or not str(value).strip().lstrip("-").isdigit():
            raise ValueError(f"a whole number from {low} to {high}")
        n = int(str(value).strip())
        if not low <= n <= high:
            raise ValueError(f"a whole number from {low} to {high}")
        return n

    return check


def _one_of(*choices: str) -> Callable[[Any], str]:
    def check(value: Any) -> str:
        v = str(value).strip().lower()
        if v not in choices:
            raise ValueError("one of: " + ", ".join(c or "(any)" for c in choices))
        return v

    return check


# What the Settings page may change, and how each value is checked.
EDITABLE: dict[str, Callable[[Any], Any]] = {
    # Search
    "search_terms": lambda v: _words(v, most=30),
    "remote_only": _flag,
    "job_type": _one_of(*config.JOB_TYPES),
    "exclude_title_words": _words,
    "exclude_companies": _words,
    "hours_old": _number(1, 24 * 30),
    "sites": _sites,
    # Apply rules
    "min_ats_to_apply": _number(0, 100),
    "apply_on": _one_of("all", "required"),
    "min_fit_to_tailor": _number(0, 100),
    "resume_max_pages": _number(1, 8),
    "resume_mode": _one_of(*config.RESUME_MODES),
}


BOOLISH = {"y", "n", "yes", "no", "on", "off", "true", "false"}


def values(cfg: config.Config) -> dict[str, Any]:
    return {k: getattr(cfg, k) for k in EDITABLE}


def _yaml() -> Any:
    from ruamel.yaml import YAML

    y = YAML()  # round-trip: keeps comments, order and quoting
    y.preserve_quotes = True
    y.width = 100
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def _render(text: str, changes: dict[str, Any]) -> str:
    """The new file's text, with comments kept."""
    try:
        from ruamel.yaml.comments import CommentedMap, CommentedSeq
    except ImportError:  # no ruamel: still correct, without the comments
        import yaml

        data = yaml.safe_load(text) or {}
        data.update(changes)
        return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    from ruamel.yaml.scalarstring import DoubleQuotedScalarString

    def safe(v: Any) -> Any:  # PyYAML (which loads the file) reads a bare off/yes as a bool
        return DoubleQuotedScalarString(v) if isinstance(v, str) and v.lower() in BOOLISH else v

    y = _yaml()
    data = y.load(text) if text.strip() else CommentedMap()
    if not isinstance(data, CommentedMap):
        raise config.ConfigError("config.yaml must be a YAML mapping")
    for key, value in changes.items():
        old = data.get(key)
        if isinstance(value, list):
            seq = CommentedSeq([safe(v) for v in value])
            block = isinstance(old, CommentedSeq) and len(old) and not old.fa.flow_style()
            if not block:  # keep a [a, b] list on one line, as it was written
                seq.fa.set_flow_style()
            value = seq
        data[key] = safe(value)
    out = io.StringIO()
    y.dump(data, out)
    return out.getvalue()


def save(root: Path, changes: dict[str, Any]) -> config.Config:
    """Apply changes from the Settings page. Raises ValueError (unknown setting, bad value)
    or config.ConfigError (the result wouldn't load); either way nothing is written."""
    if not isinstance(changes, dict) or not changes:
        raise ValueError("Nothing to save.")
    unknown = sorted(set(changes) - set(EDITABLE))
    if unknown:
        raise ValueError(f"Unknown settings: {', '.join(map(str, unknown))}")
    clean: dict[str, Any] = {}
    for key, value in changes.items():
        try:
            clean[key] = EDITABLE[key](value)
        except ValueError as exc:
            raise ValueError(f"{key} must be {exc}") from exc
    path = root / "config.yaml"
    old = path.read_text() if path.exists() else ""
    new = _render(old, clean)
    with tempfile.TemporaryDirectory(prefix="jobhunt-settings-") as tmp:
        (Path(tmp) / "config.yaml").write_text(new)
        config.load(Path(tmp))  # the same checks as at startup; raises ConfigError
    if path.exists():
        shutil.copy2(path, path.with_name("config.yaml.bak"))
    tmp_path = path.with_name("config.yaml.tmp")
    tmp_path.write_text(new)
    if path.exists():
        shutil.copymode(path, tmp_path)
    os.replace(tmp_path, path)
    return config.load(root)
