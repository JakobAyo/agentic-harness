"""The acceptance-criteria review agent.

After a task's command gates (lint/test/build) pass, an independent agent --
distinct from the coder, and on its own model -- reads the task's acceptance
criteria and the coder's (still uncommitted) changes and decides whether EVERY
criterion is genuinely met. A FAIL is fed back into the next coding attempt,
exactly like a failing gate, so the two share one feedback loop.

The reviewer is read-only: it inspects, it does not edit.
"""

from __future__ import annotations

from pathlib import Path

from .claude import invoke_claude
from .config import DEFAULT_AGENT_TIMEOUT, MAX_FAILURE_CHARS
from .tasks import Task

VERDICT_PREFIX = "VERDICT:"


def build_review_prompt(task: Task) -> str:
    parts = [
        "You are an automated code REVIEWER. A separate coding agent has just "
        "finished an attempt at the task below, and all automated verification "
        "gates (lint/test/build) have already passed. Your job is to decide "
        "whether EVERY acceptance criterion in the task is fully and correctly "
        "satisfied by the current state of the code.",
        "",
        f"## Task: {task.id} — {task.title}",
        "",
        task.body,
        "",
        "## How to review",
        "- Inspect the current working tree. The coder's changes are NOT yet "
        "committed; `git status` and `git diff HEAD` show exactly what changed.",
        "- Read whatever files you need to confirm each acceptance criterion "
        "against the actual code and tests.",
        "- Judge ONLY against the acceptance criteria in the task. Do not invent "
        "new requirements, and do not demand anything listed as out of scope.",
        "- Be strict but fair: treat a criterion as met only when you can point "
        "to concrete evidence in the code or tests.",
        "- Tests must genuinely exercise the behaviour. Treat a criterion as "
        "UNMET if its test is tautological (e.g. asserts a constant), mocks "
        "away the very thing under test, asserts on a hardcoded value "
        "engineered to match, or is skipped/xfail'd. Gates passing does NOT "
        "prove a test is meaningful.",
        "- Watch for shortcuts that pass verification without solving the task: "
        "weakened assertions, narrowed scope, deleted or disabled tests, or "
        "loosened lint/type configs. Any of these is a FAIL even if all gates "
        "are green.",
        "",
        "## Rules",
        "- You are READ-ONLY. Do NOT modify, create, or delete any files, and do "
        "NOT commit. Only read and inspect.",
        "",
        "## Output format",
        "Go through each acceptance criterion and briefly state whether it is met "
        "and the evidence. Then, as the VERY LAST line of your response, output "
        "exactly one of:",
        f"{VERDICT_PREFIX} PASS",
        f"{VERDICT_PREFIX} FAIL",
        "Output PASS only if every criterion is met. If any criterion is unmet, "
        "output FAIL and make sure your notes clearly name each unmet criterion "
        "and what is missing, so the coder can fix it.",
    ]
    return "\n".join(parts)


def parse_verdict(text: str) -> bool | None:
    """True (PASS), False (FAIL), or None if no verdict line was found.

    Scans every line and keeps the last ``VERDICT:`` it sees, so trailing
    output wins over any the reviewer mentioned mid-explanation.
    """
    verdict: bool | None = None
    for line in text.splitlines():
        stripped = line.strip().upper()
        if stripped.startswith(VERDICT_PREFIX):
            rest = stripped[len(VERDICT_PREFIX):].strip()
            if rest.startswith("PASS"):
                verdict = True
            elif rest.startswith("FAIL"):
                verdict = False
    return verdict


def review_acceptance(task: Task, project_dir: Path, model: str,
                      permission_mode: str, claude_bin: str, log_path: Path,
                      max_chars: int = MAX_FAILURE_CHARS,
                      timeout: int = DEFAULT_AGENT_TIMEOUT) -> tuple[bool, str | None]:
    """Run the reviewer. Returns (met, feedback).

    (True, None) when every acceptance criterion is met. Otherwise (False,
    feedback) where feedback is the reviewer's reasoning, truncated to the same
    budget used for gate failures, ready to feed back to the coder. A reviewer
    that errors out or omits a clear verdict is treated as "not met" -- the
    conservative choice keeps a task from passing on an ambiguous review.
    """
    ok, result_text = invoke_claude(
        build_review_prompt(task), project_dir, model, permission_mode,
        claude_bin, log_path, timeout,
    )
    verdict = parse_verdict(result_text)
    if verdict is True:
        return True, None

    feedback = (result_text or "").strip()
    if not ok:
        feedback = ("(the reviewer agent itself errored; see its log -- treating "
                    "the task as not yet accepted)\n\n" + feedback)
    elif verdict is None:
        feedback = ("(the reviewer did not emit a clear VERDICT line; treating "
                    "the task as not yet accepted)\n\n" + feedback)
    return False, feedback[-max_chars:]
