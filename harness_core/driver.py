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

    def build_interactive_cmd(self, prompt: str, model: str, access: str,
                              bin: str) -> list[str]:
        """Same invocation as `build_cmd`, minus the headless/print-mode flags
        (`-p`, `--output-format json`) -- the prompt stays a positional
        argument so the interactive session opens seeded with it."""
        return [
            bin, prompt,
            "--model", model,
            "--permission-mode", self.permission_modes[access],
        ]

    def parse_result(self, returncode: int, raw: str, timed_out: bool,
                     timeout: int) -> tuple[bool, str, dict | None]:
        """Unwrap `claude`'s `--output-format json` envelope into
        ``(ok, result_text, usage)``, falling back to the raw text if it
        isn't valid JSON. ``usage`` is the cost/token/timing data pulled from
        the envelope (each field `None` when the envelope lacks it), or
        `None` entirely when the raw output isn't valid JSON or the call
        timed out."""
        if timed_out:
            return (False, f"agent exceeded the {timeout}s time limit and was killed",
                    None)
        result_text, is_error = raw, returncode != 0
        usage = None
        try:
            data = json.loads(raw)
            result_text = data.get("result", raw)
            is_error = bool(data.get("is_error", is_error))
            usage_obj = data.get("usage") or {}
            denials = data.get("permission_denials")
            usage = {
                "total_cost_usd": data.get("total_cost_usd"),
                "duration_ms": data.get("duration_ms"),
                "duration_api_ms": data.get("duration_api_ms"),
                "num_turns": data.get("num_turns"),
                "session_id": data.get("session_id"),
                "stop_reason": data.get("stop_reason"),
                "permission_denials": (len(denials) if isinstance(denials, list)
                                       else None),
                "input_tokens": usage_obj.get("input_tokens"),
                "output_tokens": usage_obj.get("output_tokens"),
                "cache_read_input_tokens": usage_obj.get("cache_read_input_tokens"),
                "cache_creation_input_tokens": usage_obj.get("cache_creation_input_tokens"),
                "model_usage": data.get("modelUsage"),
            }
        except (json.JSONDecodeError, AttributeError):
            pass
        return (not is_error), result_text, usage


class PiDriver:
    """The `pi` CLI (the pi headless coding agent), via `pi -p` print mode."""

    name = "pi"
    default_bin = "pi"
    skills_dir_name = ".pi"
    default_review_model = "deepseek/deepseek-v4-pro"
    default_coding_model = "deepseek/deepseek-v4-flash"

    # pi has no interactive permission prompts -- in print mode it runs its
    # tools unattended -- so "who may edit" is expressed as a `--tools`
    # allowlist instead of a permission mode. Empty ("write") leaves pi's
    # built-in tool defaults in place; the reviewer ("read") gets a read-only
    # set so it can inspect but never mutate the tree.
    default_tools = {"write": "", "read": "read,grep,find,ls"}

    def __init__(self, tools: dict[str, str] | None = None):
        self.tools = {**self.default_tools, **(tools or {})}

    def build_cmd(self, prompt: str, model: str, access: str, bin: str) -> list[str]:
        cmd = [bin, "-p", prompt, "--model", model, "--approve", "--no-session"]
        allowlist = self.tools[access]
        if allowlist:
            cmd += ["--tools", allowlist]
        return cmd

    def build_interactive_cmd(self, prompt: str, model: str, access: str,
                              bin: str) -> list[str]:
        """Same invocation as `build_cmd`, minus the headless flags (`-p`,
        `--approve`, `--no-session`) -- the prompt stays a positional
        argument so the interactive session opens seeded with it. The
        `--tools` allowlist is kept when the resolved role has one."""
        cmd = [bin, prompt, "--model", model]
        allowlist = self.tools[access]
        if allowlist:
            cmd += ["--tools", allowlist]
        return cmd

    def parse_result(self, returncode: int, raw: str, timed_out: bool,
                     timeout: int) -> tuple[bool, str, dict | None]:
        """pi prints its final assistant text straight to stdout in print
        mode -- there is no JSON envelope to unwrap, so success is just a
        clean exit code. ``usage`` is always `None`: pi has no envelope to
        extract cost/token/timing data from."""
        if timed_out:
            return (False, f"agent exceeded the {timeout}s time limit and was killed",
                    None)
        return (returncode == 0), raw, None


_DRIVERS = {"claude": ClaudeDriver, "pi": PiDriver}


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
