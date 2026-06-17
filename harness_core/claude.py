"""Prompt building + headless Claude Code (`claude -p`) invocation."""

from __future__ import annotations

import json
from pathlib import Path

from ._subprocess import run_capped
from .config import DEFAULT_AGENT_TIMEOUT, MAX_FAILURE_CHARS
from .tasks import Task


def build_prompt(task: Task, verify_cmds: list[str], prev_failure: str | None,
                 max_failure_chars: int = MAX_FAILURE_CHARS,
                 stack: str | None = None) -> str:
    intro = ("You are an automated coding agent working inside an existing "
             "software project.")
    if stack and stack != "generic":
        intro += f" The project's detected stack is: {stack}."
    intro += (" You are implementing EXACTLY ONE task. Do not work ahead on "
              "other tasks.")

    if verify_cmds:
        gates = "\n".join(f"  $ {c}" for c in verify_cmds)
        verify_section = [
            "## How your work will be verified",
            "After you finish, the harness runs these commands from the "
            "project root. They MUST all exit 0:",
            gates,
            "",
            "Implement the task so that every acceptance criterion is met and "
            "all verification commands pass.",
        ]
    else:
        verify_section = [
            "## How your work will be verified",
            "No automated gates are configured for this task. Make sure every "
            "acceptance criterion in the task is fully and correctly satisfied.",
        ]

    parts = [
        intro,
        "",
        f"## Task: {task.id} — {task.title}",
        "",
        task.body,
        "",
        *verify_section,
        "",
        "## Rules",
        "- Follow the existing code style, structure, and conventions of the project.",
        "- Change only what is needed for THIS task; do not refactor unrelated code.",
        "- Fix the real cause of failures; do not weaken tests, types, or lint configs to pass.",
        "- Do NOT run git commands; the harness handles commits.",
    ]
    if prev_failure:
        parts += [
            "",
            "## Your previous attempt did NOT pass",
            "Below is the feedback from the previous attempt -- either a failing "
            "verification command with its output, or acceptance criteria that an "
            "independent reviewer judged unmet. Diagnose the root cause and fix it.",
            "",
            "```",
            prev_failure[-max_failure_chars:],
            "```",
        ]
    return "\n".join(parts)


def invoke_claude(prompt: str, project_dir: Path, model: str,
                  permission_mode: str, claude_bin: str,
                  log_path: Path,
                  timeout: int = DEFAULT_AGENT_TIMEOUT) -> tuple[bool, str]:
    """Run `claude -p` headless. Returns (ok, result_text)."""
    cmd = [
        claude_bin, "-p", prompt,
        "--model", model,
        "--permission-mode", permission_mode,
        "--output-format", "json",
    ]
    returncode, raw, err, timed_out = run_capped(cmd, cwd=project_dir, timeout=timeout)

    result_text, is_error = raw, returncode != 0
    if timed_out:
        err += f"\n[HARNESS: agent killed after {timeout}s]"
        result_text = f"agent exceeded the {timeout}s time limit and was killed"
    else:
        try:
            data = json.loads(raw)
            result_text = data.get("result", raw)
            is_error = bool(data.get("is_error", is_error))
        except (json.JSONDecodeError, AttributeError):
            pass

    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(
        f"=== PROMPT ===\n{prompt}\n\n=== STDOUT ===\n{raw}\n\n"
        f"=== STDERR ===\n{err}\n\n[exit code: {returncode}]\n",
        encoding="utf-8",
    )
    return (not is_error), result_text
