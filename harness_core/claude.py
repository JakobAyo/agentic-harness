"""Prompt building + headless Claude Code (`claude -p`) invocation."""

from __future__ import annotations

import json
from pathlib import Path

from ._subprocess import run_capped
from .config import DEFAULT_AGENT_TIMEOUT, MAX_FAILURE_CHARS
from .specs import Spec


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


_FAILURE_HISTORY_MARKER = "## Your previous attempts did NOT pass"


def _compose_summary(prompt: str) -> str:
    """One-line, scannable readout of what filled the prompt: total size vs.
    the failure-history portion (both approximate char-count proxies for
    tokens, since the harness is stdlib-only and has no tokenizer)."""
    total_chars = len(prompt)
    marker_idx = prompt.find(_FAILURE_HISTORY_MARKER)
    history_chars = len(prompt) - marker_idx if marker_idx != -1 else 0
    return (f"[composition] total≈{total_chars} chars, "
            f"failure-history≈{history_chars} chars")


def build_prompt(spec: Spec, failure_history: list[dict] | None,
                 max_failure_chars: int = MAX_FAILURE_CHARS,
                 stack: str | None = None) -> str:
    intro = ("You are an automated coding agent working inside an existing "
             "software project.")
    if stack and stack != "generic":
        intro += f" The project's detected stack is: {stack}."
    intro += (" You are implementing EXACTLY ONE spec. Do not work ahead on "
              "other specs.")

    parts = [
        intro,
        "",
        f"## Spec: {spec.id} — {spec.title}",
        "",
        spec.body,
        "",
        "## Rules",
        "- Follow the existing code style, structure, and conventions of the project.",
        "- Change only what is needed for THIS spec; do not refactor unrelated code.",
        "- Fix the real cause of failures; do not weaken tests, types, or lint configs to pass.",
        "- If the spec has a `## Files` section, treat its ADD/MODIFY/DELETE/RENAME "
        "tags as an enforced plan: edit the tagged existing files in place rather "
        "than creating duplicates, and do not silently restructure. If you truly "
        "need a file it doesn't list, make the minimal change and note why.",
        "- Do NOT run git commands; the harness handles commits.",
    ]
    if failure_history:
        parts += _render_failure_history(failure_history, max_failure_chars)
    return "\n".join(parts)


def invoke_claude(prompt: str, project_dir: Path, model: str,
                  permission_mode: str, claude_bin: str,
                  log_path: Path,
                  timeout: int = DEFAULT_AGENT_TIMEOUT,
                  log_composition: bool = False) -> tuple[bool, str]:
    """Run `claude -p` headless. Returns (ok, result_text).

    `log_composition` prefixes the log with a one-line prompt-composition
    summary (total vs. failure-history size) -- only meaningful for the coder
    prompt, which is the only one that grows a failure-history section.
    """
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

    composition_header = f"{_compose_summary(prompt)}\n\n" if log_composition else ""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(
        f"{composition_header}=== PROMPT ===\n{prompt}\n\n=== STDOUT ===\n{raw}\n\n"
        f"=== STDERR ===\n{err}\n\n[exit code: {returncode}]\n",
        encoding="utf-8",
    )
    return (not is_error), result_text
