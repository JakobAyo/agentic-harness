"""The acceptance-criteria review agent.

After a spec's command gates (lint/test/build) pass, an independent agent --
distinct from the coder, and on its own model -- reads the spec's acceptance
criteria and the coder's (still uncommitted) changes and decides whether EVERY
criterion is genuinely met. A FAIL is fed back into the next coding attempt,
exactly like a failing gate, so the two share one feedback loop.

The reviewer is read-only: it inspects, it does not edit.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

from .agent import invoke_agent
from .config import DEFAULT_AGENT_TIMEOUT, MAX_FAILURE_CHARS
from .specs import Spec, select_sections, split_sections

VERDICT_PREFIX = "VERDICT:"

# The sections the acceptance reviewer actually judges. Acceptance Criteria
# is required -- without it there is nothing to review -- so its absence
# falls back to the full spec body rather than risk silently dropping a
# criterion written under an unrecognised heading.
_ACCEPTANCE_SECTIONS = ["goal", "acceptance criteria", "out of scope"]
_ACCEPTANCE_REQUIRED = {"acceptance criteria"}


class ReviewerVerdict(NamedTuple):
    lens: str | None
    passed: bool
    log_path: Path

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


def _lens_label(lens: str) -> str:
    return lens.split(" -- ", 1)[0].strip()


def build_review_prompt(spec: Spec, lens: str | None = None) -> str:
    body = select_sections(split_sections(spec.body), _ACCEPTANCE_SECTIONS,
                           required=_ACCEPTANCE_REQUIRED)
    if body is None:
        body = spec.body
    parts = [
        "You are an automated code REVIEWER. A separate coding agent has just "
        "finished an attempt at the spec below, and all automated verification "
        "gates (lint/test/build) have already passed. Your job is to decide "
        "whether EVERY acceptance criterion in the spec is fully and correctly "
        "satisfied by the current state of the code.",
        "",
        f"## Spec: {spec.id} — {spec.title}",
        "",
        body,
        "",
        "## How to review",
        "- Use the `acceptance-review` skill for the full methodology, including "
        "how to spot gamed tests and shortcuts that pass gates without solving "
        "the spec.",
    ]
    if lens:
        parts.append(
            f"- You are one of several independent reviewers on this spec; your "
            f"assigned focus is: {lens} Still judge every acceptance criterion, "
            f"but weigh this lens most heavily."
        )
    parts += [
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


def _run_single_reviewer(spec: Spec, project_dir: Path, model: str,
                         bin: str, driver, log_path: Path,
                         timeout: int, lens: str | None) -> tuple[bool, str | None]:
    """Run one reviewer. Returns (met, feedback), feedback untruncated.

    A reviewer that errors out or omits a clear verdict is treated as "not
    met" -- the conservative choice keeps a spec from passing on an
    ambiguous review.
    """
    ok, result_text = invoke_agent(
        build_review_prompt(spec, lens), project_dir, model,
        access="read", bin=bin, driver=driver, log_path=log_path, timeout=timeout,
    )
    verdict = parse_verdict(result_text)
    if verdict is True:
        return True, None

    feedback = (result_text or "").strip()
    if not ok:
        feedback = ("(the reviewer agent itself errored; see its log -- treating "
                    "the spec as not yet accepted)\n\n" + feedback)
    elif verdict is None:
        feedback = ("(the reviewer did not emit a clear VERDICT line; treating "
                    "the spec as not yet accepted)\n\n" + feedback)
    return False, feedback


def _panel_log_path(log_path: Path, index: int) -> Path:
    return log_path.with_name(f"{log_path.stem}.r{index + 1}{log_path.suffix}")


def review_acceptance(spec: Spec, project_dir: Path, model: str,
                      bin: str, driver, log_path: Path,
                      max_chars: int = MAX_FAILURE_CHARS,
                      timeout: int = DEFAULT_AGENT_TIMEOUT,
                      panel_size: int = 1,
                      ) -> tuple[bool, str | None, list[ReviewerVerdict]]:
    """Run the acceptance reviewer(s). Returns (met, feedback, verdicts).

    With ``panel_size`` 1 (the default), this runs exactly one reviewer, same
    as before. With a larger panel, that many independent reviewers run
    concurrently, each steered toward a distinct lens (see LENSES), and the
    overall verdict is PASS only when a majority of them return PASS.

    ``met`` is (True, None) when the panel passes, else (False, feedback) where
    feedback aggregates the dissenting (FAIL) reviewers' findings, truncated to
    the same budget used for gate failures, ready to feed back to the coder.

    ``verdicts`` is one :class:`ReviewerVerdict` per reviewer, in panel order,
    for the reporter to break down which lens passed or failed. It is returned
    whether the panel passed or failed.
    """
    panel_size = max(1, panel_size)

    def _task(i: int) -> tuple[bool, str | None, str | None, Path]:
        lens = LENSES[i % len(LENSES)] if panel_size > 1 else None
        rlog = log_path if panel_size == 1 else _panel_log_path(log_path, i)
        try:
            ok, fb = _run_single_reviewer(spec, project_dir, model, bin, driver,
                                          rlog, timeout, lens)
        except Exception as exc:
            ok, fb = False, f"(reviewer raised an unexpected exception: {exc})"
        return ok, fb, _lens_label(lens) if lens else None, rlog

    with ThreadPoolExecutor(max_workers=panel_size) as executor:
        futures = [executor.submit(_task, i) for i in range(panel_size)]

    # Collect in submission order so verdicts[i] always belongs to reviewer i.
    verdicts: list[ReviewerVerdict] = []
    feedbacks: list[str | None] = []
    for fut in futures:
        ok, fb, lens_label, rlog = fut.result()
        verdicts.append(ReviewerVerdict(lens=lens_label, passed=ok, log_path=rlog))
        feedbacks.append(fb)

    passes = sum(1 for v in verdicts if v.passed)
    if passes * 2 > panel_size:
        return True, None, verdicts

    dissenting = [(i, v, fb) for i, (v, fb) in enumerate(zip(verdicts, feedbacks))
                  if not v.passed]
    if panel_size == 1:
        return False, (dissenting[0][2] or "")[-max_chars:], verdicts

    aggregated = "\n\n".join(
        f"### Reviewer {i + 1} ({v.lens})\n{fb or ''}" for i, v, fb in dissenting
    )
    return False, aggregated[-max_chars:], verdicts
