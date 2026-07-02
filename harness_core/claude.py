"""Prompt building + headless Claude Code (`claude -p`) invocation."""

from __future__ import annotations

import json
from pathlib import Path

from ._subprocess import run_capped
from .config import DEFAULT_AGENT_TIMEOUT, MAX_CONVENTIONS_CHARS, MAX_FAILURE_CHARS
from .tasks import Task

CONVENTIONS_FILENAMES = ("CLAUDE.md", "CONVENTIONS.md")


def _load_conventions(project_dir: Path | None,
                      max_chars: int = MAX_CONVENTIONS_CHARS) -> str | None:
    """Read the target project's own convention doc, if any, truncated to
    `max_chars` so an oversized file can't dominate the prompt."""
    if project_dir is None:
        return None
    for name in CONVENTIONS_FILENAMES:
        path = project_dir / name
        if path.is_file():
            return path.read_text(encoding="utf-8", errors="replace")[:max_chars]
    return None


def _condense(text: str, limit: int) -> str:
    """Collapse whitespace and truncate to `limit` chars for a one-line summary."""
    flat = " ".join(text.split())
    if len(flat) <= limit:
        return flat
    return flat[:max(limit - 1, 0)] + "…"


def _render_failure_history(history: list[dict], max_chars: int) -> list[str]:
    """Render every prior failed attempt into prompt lines within `max_chars`
    total -- older attempts condensed, the most recent shown in full (or as
    much of it as the remaining budget allows)."""
    latest = history[-1]
    older = history[:-1]

    lines = [
        "",
        "## Your previous attempts did NOT pass",
        "Below is feedback from every prior attempt -- earlier attempts are "
        "condensed, the most recent is shown in full. Diagnose the root cause "
        "and fix it; do not repeat a fix that already failed.",
    ]

    latest_budget = max_chars
    if older:
        older_total_budget = max(max_chars // 4, 40)
        per_item = max(older_total_budget // len(older), 40)
        lines += ["", "### Earlier attempts (condensed)"]
        for h in older:
            lines.append(f"- Attempt {h['attempt']}: {_condense(h['report'], per_item)}")
        # Never let the older summaries crowd out the latest failure -- it
        # always keeps at least half the total budget.
        latest_budget = max(max_chars - per_item * len(older), max_chars // 2)

    lines += [
        "",
        f"### Attempt {latest['attempt']} (most recent)",
        "```",
        latest["report"][-latest_budget:],
        "```",
    ]
    return lines


def build_prompt(task: Task, failure_history: list[dict] | None,
                 max_failure_chars: int = MAX_FAILURE_CHARS,
                 stack: str | None = None,
                 project_dir: Path | None = None,
                 max_conventions_chars: int = MAX_CONVENTIONS_CHARS) -> str:
    intro = ("You are an automated coding agent working inside an existing "
             "software project.")
    if stack and stack != "generic":
        intro += f" The project's detected stack is: {stack}."
    intro += (" You are implementing EXACTLY ONE task. Do not work ahead on "
              "other tasks.")

    parts = [
        intro,
        "",
        f"## Task: {task.id} — {task.title}",
        "",
        task.body,
        "",
        "## Rules",
        "- Follow the existing code style, structure, and conventions of the project.",
        "- Change only what is needed for THIS task; do not refactor unrelated code.",
        "- Fix the real cause of failures; do not weaken tests, types, or lint configs to pass.",
        "- Do NOT run git commands; the harness handles commits.",
    ]
    conventions = _load_conventions(project_dir, max_conventions_chars)
    if conventions:
        parts += [
            "",
            "## Project conventions",
            "The target project documents its own conventions below. Follow them.",
            "",
            conventions,
        ]
    if failure_history:
        parts += _render_failure_history(failure_history, max_failure_chars)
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
