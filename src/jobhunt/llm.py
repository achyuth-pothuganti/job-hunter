"""Ask Claude Code (`claude -p`) for a JSON answer that matches a schema.

It runs with no tools at all (--restricted, --tools ""), no MCP servers and no saved
session: the prompt carries everything it needs, and it can't touch files or the web.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Any, Protocol


class LLMError(Exception):
    pass


class Ask(Protocol):
    def __call__(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]: ...


@dataclass(slots=True)
class ClaudeCLI:
    model: str = "sonnet"
    claude_bin: str = "claude"
    timeout_s: float = 300
    total_cost_usd: float = 0.0

    def command(self, schema: dict[str, Any]) -> list[str]:
        return [
            self.claude_bin,
            "-p",
            "--output-format",
            "json",
            "--json-schema",
            json.dumps(schema, separators=(",", ":")),
            "--model",
            self.model,
            "--restricted",
            "--strict-mcp-config",
            "--tools",
            "",
            "--no-session-persistence",
        ]

    def __call__(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="jobhunt-") as empty_dir:
            try:
                proc = subprocess.run(
                    self.command(schema),
                    input=prompt,
                    capture_output=True,
                    text=True,
                    cwd=empty_dir,  # nothing to read even if a tool slipped through
                    timeout=self.timeout_s,
                    env={**os.environ, "CI": "1"},
                    check=False,
                )
            except FileNotFoundError as exc:
                raise LLMError("Claude Code isn't installed (no 'claude' command).") from exc
            except subprocess.TimeoutExpired as exc:
                raise LLMError(f"Claude took longer than {self.timeout_s:.0f}s.") from exc
        return self.parse(proc.stdout, proc.stderr, proc.returncode)

    def parse(self, stdout: str, stderr: str = "", code: int = 0) -> dict[str, Any]:
        try:
            event = json.loads(stdout.strip().splitlines()[-1]) if stdout.strip() else None
        except ValueError:
            event = None
        if not isinstance(event, dict):
            detail = (stderr or stdout).strip()[-300:] or f"exit code {code}"
            raise LLMError(f"Claude gave no answer: {detail}")
        self.total_cost_usd += float(event.get("total_cost_usd") or 0)
        if event.get("is_error") or event.get("subtype") not in (None, "success"):
            raise LLMError(f"Claude stopped: {event.get('subtype')} {event.get('result', '')}")
        answer = event.get("structured_output")
        if not isinstance(answer, dict):
            try:
                answer = json.loads(event.get("result") or "")
            except ValueError:
                answer = None
        if not isinstance(answer, dict):
            raise LLMError("Claude's answer wasn't in the expected format.")
        return answer
