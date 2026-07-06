"""The driver seam: everything specific to one agent CLI lives behind this
interface -- its executable, the skills directory a project delivers bundled
skills into, its default models, how to build an invocation command for a
given access role, and how to parse a completed run's result.

Call sites (runner, review, structure, docs, git) never build a CLI command
or parse its output directly; they go through `agent.invoke_agent`, which
delegates to the active driver. This is what lets a second backend be added
later without touching every call site.

Access roles are driver-neutral: `write` lets the agent edit the project,
`read` must never allow edits (the acceptance/structure reviewers rely on
this to stay read-only). Each driver maps these onto whatever its own CLI
uses to express that -- for `claude`, `--permission-mode`.
"""

from __future__ import annotations

import json


class ClaudeDriver:
    """The `claude` CLI (Claude Code), headless via `claude -p`."""

    name = "claude"
    default_bin = "claude"
    skills_dir_name = ".claude"
    default_review_model = "claude-opus-4-8"
    default_coding_model = "claude-sonnet-4-6"

    # Access role -> `claude --permission-mode` value. Overridable per role
    # (HARNESS_PERMISSION_MODE for `write`, HARNESS_REVIEW_PERMISSION_MODE for
    # `read`) so existing .env / CLI overrides keep working unchanged.
    default_permission_modes = {"write": "acceptEdits", "read": "plan"}

    def __init__(self, permission_modes: dict[str, str] | None = None):
        self.permission_modes = {**self.default_permission_modes,
                                 **(permission_modes or {})}

    def build_cmd(self, prompt: str, model: str, access: str, bin: str) -> list[str]:
        return [
            bin, "-p", prompt,
            "--model", model,
            "--permission-mode", self.permission_modes[access],
            "--output-format", "json",
        ]

    def parse_result(self, returncode: int, raw: str, timed_out: bool,
                     timeout: int) -> tuple[bool, str]:
        """Unwrap `claude`'s `--output-format json` envelope into
        ``(ok, result_text)``, falling back to the raw text if it isn't
        valid JSON."""
        if timed_out:
            return False, f"agent exceeded the {timeout}s time limit and was killed"
        result_text, is_error = raw, returncode != 0
        try:
            data = json.loads(raw)
            result_text = data.get("result", raw)
            is_error = bool(data.get("is_error", is_error))
        except (json.JSONDecodeError, AttributeError):
            pass
        return (not is_error), result_text


_DRIVERS = {"claude": ClaudeDriver}


def get_driver(name: str):
    """Look up a driver class by its `HARNESS_DRIVER` / `--driver` name.

    Raises ``ValueError`` for an unknown name so selecting a bad driver fails
    fast instead of silently falling back to a default.
    """
    try:
        return _DRIVERS[name]
    except KeyError:
        raise ValueError(
            f"unknown HARNESS_DRIVER '{name}'; available drivers: "
            + ", ".join(sorted(_DRIVERS))
        ) from None
