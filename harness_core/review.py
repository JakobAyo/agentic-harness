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

# Distinct lenses for a multi-reviewer panel (see review_acceptance's
# panel_size). Each steers a reviewer toward one class of problem, so a panel
# adds perspective instead of just repeating the same read of the diff.
LENSES = [
    "correctness -- does the implementation genuinely satisfy each acceptance "
    "criterion, with no logic errors, missed edge cases, or criteria that are "
    "only partially met?",
    "test quality -- do the tests genuinely exercise the required behaviour? "
    "Treat tautological, mocked-away, hardcoded, or skipped/xfail'd tests as "
    "evidence the criterion is unmet.",
    "scope -- does the change stick to what the acceptance criteria ask for, "
    "with no scope creep, unrelated edits, or shortcuts (weakened assertions, "
    "narrowed requirements, loosened lint/type configs) that dodge a "
    "requirement?",
]


def build_review_prompt(task: Task, lens: str | None = None) -> str:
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
    ]
    if lens:
        parts.append(
            f"- You are one of several independent reviewers on this task; your "
            f"assigned focus is: {lens} Still judge every acceptance criterion, "
            f"but weigh this lens most heavily."
        )
    parts += [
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


def _run_single_reviewer(task: Task, project_dir: Path, model: str,
                         permission_mode: str, claude_bin: str, log_path: Path,
                         timeout: int, lens: str | None) -> tuple[bool, str | None]:
    """Run one reviewer. Returns (met, feedback), feedback untruncated.

    A reviewer that errors out or omits a clear verdict is treated as "not
    met" -- the conservative choice keeps a task from passing on an
    ambiguous review.
    """
    ok, result_text = invoke_claude(
        build_review_prompt(task, lens), project_dir, model, permission_mode,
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
    return False, feedback


def _panel_log_path(log_path: Path, index: int) -> Path:
    return log_path.with_name(f"{log_path.stem}.r{index + 1}{log_path.suffix}")


def review_acceptance(task: Task, project_dir: Path, model: str,
                      permission_mode: str, claude_bin: str, log_path: Path,
                      max_chars: int = MAX_FAILURE_CHARS,
                      timeout: int = DEFAULT_AGENT_TIMEOUT,
                      panel_size: int = 1) -> tuple[bool, str | None]:
    """Run the acceptance reviewer(s). Returns (met, feedback).

    With ``panel_size`` 1 (the default), this runs exactly one reviewer, same
    as before. With a larger panel, that many independent reviewers run
    sequentially, each steered toward a distinct lens (see LENSES), and the
    overall verdict is PASS only when a majority of them return PASS.

    (True, None) when the panel passes. Otherwise (False, feedback) where
    feedback aggregates the dissenting (FAIL) reviewers' findings, truncated
    to the same budget used for gate failures, ready to feed back to the
    coder.
    """
    panel_size = max(1, panel_size)
    results = []
    for i in range(panel_size):
        lens = LENSES[i % len(LENSES)] if panel_size > 1 else None
        rlog = log_path if panel_size == 1 else _panel_log_path(log_path, i)
        results.append(_run_single_reviewer(
            task, project_dir, model, permission_mode, claude_bin, rlog,
            timeout, lens,
        ))

    passes = sum(1 for ok, _ in results if ok)
    if passes * 2 > panel_size:
        return True, None

    dissenting = [(i, feedback) for i, (ok, feedback) in enumerate(results) if not ok]
    if panel_size == 1:
        return False, (dissenting[0][1] or "")[-max_chars:]

    aggregated = "\n\n".join(
        f"### Reviewer {i + 1}\n{feedback or ''}" for i, feedback in dissenting
    )
    return False, aggregated[-max_chars:]
