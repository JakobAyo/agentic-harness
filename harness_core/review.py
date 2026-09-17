"""The acceptance-criteria review agent.

After a spec's command gates (lint/test/build) pass, an independent agent --
distinct from the coder, and on its own model -- reads the spec's acceptance
criteria and the coder's (still uncommitted) changes and decides whether EVERY
criterion is genuinely met. A FAIL is fed back into the next coding attempt,
exactly like a failing gate, so the two share one feedback loop.

The reviewer is read-only: it inspects, it does not edit.
"""

from __future__ import annotations

import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

from .agent import invoke_agent
from .config import DEFAULT_AGENT_TIMEOUT, MAX_FAILURE_CHARS
from .specs import Spec, select_sections, split_sections
from . import telemetry

VERDICT_PREFIX = "VERDICT:"

# parse_verdict tolerates Markdown decoration (bold, headings, blockquotes,
# list markers, inline code) and stray punctuation/emoji around the label or
# value -- only the letters and the colon are load-bearing, so decoration is
# scrubbed by dropping everything that isn't a letter, digit, colon, or
# whitespace before the label/value are matched.
_VERDICT_NOISE_RE = re.compile(r"[^A-Za-z0-9:\s]+")
_VERDICT_LABEL_RE = re.compile(r"\bVERDICT\s*:\s*(.*)$", re.IGNORECASE)
_PASS_TOKEN_RE = re.compile(r"\bPASS(?:ED)?\b", re.IGNORECASE)
_FAIL_TOKEN_RE = re.compile(r"\bFAIL(?:ED)?\b", re.IGNORECASE)

# parse_findings uses a separate noise strategy that preserves the | field
# separator. Inline Markdown decoration is stripped with a targeted RE; leading
# line-level decoration (headings, blockquotes, list markers) is stripped with
# a prefix RE. The AC id normaliser accepts AC-N, ACN, and ac N variants.
_FINDINGS_INLINE_DECOR_RE = re.compile(r"[*_`~]+")
_FINDINGS_LINE_PREFIX_RE = re.compile(r"^(?:[#>*\-]+\s*|\d+\.\s*)")
_FINDINGS_LABEL_RE = re.compile(r"\bFINDING\s*:\s*(.+)$", re.IGNORECASE)
_AC_ID_RE = re.compile(r"\bAC[\s\-]?(\d+)\b", re.IGNORECASE)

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
    verdict: bool | None


class CriterionFinding(NamedTuple):
    criterion_id: str  # normalised, e.g. "AC-1"
    met: bool          # True iff reviewer reported MET; anything else is False
    location: str      # evidence location from the FINDING: line
    note: str          # short note from the FINDING: line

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
        "and the evidence. Before your final verdict, emit one plain, undecorated "
        "line per acceptance criterion, in the order the criteria appear in the "
        "spec, using exactly this format:",
        "FINDING: AC-N | MET | <evidence location> | <short note>",
        "Use MET if the criterion is fully and correctly satisfied; use UNMET for "
        "anything else, including partial satisfaction. Number the criteria 1-based "
        "in the order they appear in the spec (AC-1 for the first criterion, AC-2 "
        "for the second, and so on). Do not add any Markdown decoration to "
        "FINDING: lines.",
        "Then, as the VERY LAST line of your response, output exactly one of the "
        "following as a plain, undecorated line -- no bold, heading, blockquote, "
        "list marker, code formatting, or other Markdown decoration around it:",
        f"{VERDICT_PREFIX} PASS",
        f"{VERDICT_PREFIX} FAIL",
        "Output PASS only if every criterion is met. If any criterion is unmet, "
        "output FAIL and make sure your notes clearly name each unmet criterion "
        "and what is missing, so the coder can fix it.",
    ]
    return "\n".join(parts)


def parse_verdict(text: str) -> bool | None:
    """True (PASS), False (FAIL), or None if no usable verdict line was found.

    Scans every line and keeps the last recognisable ``VERDICT:`` line, so
    trailing output wins over any the reviewer mentioned mid-explanation. A
    line may be dressed up with Markdown (bold, headings, blockquotes, list
    markers, inline code) or have punctuation/emoji around the label or
    value -- that decoration is scrubbed before matching. A line whose label
    is followed by both a PASS and a FAIL token is ambiguous and resets the
    verdict to None rather than silently picking one; a line that mentions
    "verdict" without a usable PASS/FAIL token after it is not a verdict line
    at all and leaves whatever verdict came before it untouched.
    """
    if not text:
        return None

    verdict: bool | None = None
    for line in text.splitlines():
        cleaned = " ".join(_VERDICT_NOISE_RE.sub(" ", line).split())
        match = _VERDICT_LABEL_RE.search(cleaned)
        if not match:
            continue
        value = match.group(1)
        has_pass = bool(_PASS_TOKEN_RE.search(value))
        has_fail = bool(_FAIL_TOKEN_RE.search(value))
        if has_pass and has_fail:
            verdict = None
        elif has_pass:
            verdict = True
        elif has_fail:
            verdict = False
        # else: label present but no recognisable token -- not a verdict
        # line, leave the running verdict untouched.
    return verdict


def _normalise_criterion_id(raw: str) -> str | None:
    """Return "AC-N" for any recognisable AC id variant, or None if unrecognisable."""
    m = _AC_ID_RE.search(raw)
    if not m:
        return None
    return f"AC-{m.group(1)}"


def parse_findings(text: str) -> list[CriterionFinding]:
    """Parse FINDING: lines from a reviewer's output into an ordered list.

    Each recognisable FINDING: line yields one CriterionFinding; malformed
    lines are skipped without raising. Returns an empty list when no FINDING:
    lines are found or when ``text`` is empty/None.
    """
    if not text:
        return []
    findings: list[CriterionFinding] = []
    for line in text.splitlines():
        cleaned = _FINDINGS_LINE_PREFIX_RE.sub("", line.strip())
        cleaned = _FINDINGS_INLINE_DECOR_RE.sub("", cleaned)
        m = _FINDINGS_LABEL_RE.search(cleaned)
        if not m:
            continue
        parts = [p.strip() for p in m.group(1).split("|")]
        if len(parts) != 4:
            continue
        criterion_raw, status_raw, location, note = parts
        criterion_id = _normalise_criterion_id(criterion_raw)
        if criterion_id is None:
            continue
        findings.append(CriterionFinding(
            criterion_id=criterion_id,
            met=status_raw.upper() == "MET",
            location=location,
            note=note,
        ))
    return findings


def _aggregate_dissenting_feedback(
    dissenting: list[tuple[int, ReviewerVerdict, str | None]],
    max_chars: int,
) -> str:
    """Group dissenting findings by criterion id, deduplicate, and trim to budget.

    Every unmet criterion is represented even when combined reviewer text
    exceeds ``max_chars``. Prose-only reviewers (no parseable FINDING: lines)
    contribute their raw text as separate sections. Trimming is marked
    explicitly with ``[trimmed]``; a whole section is never silently dropped.
    """
    criterion_entries: dict[str, list[tuple[str, str, str]]] = {}
    prose_sections: list[tuple[str, str]] = []

    for i, v, fb in dissenting:
        reviewer_label = (f"Reviewer {i + 1} ({v.lens})" if v.lens
                          else f"Reviewer {i + 1}")
        text = fb or ""
        unmet = [f for f in parse_findings(text) if not f.met]

        if not unmet:
            if text.strip():
                prose_sections.append((reviewer_label, text))
        else:
            for finding in unmet:
                cid = finding.criterion_id
                if cid not in criterion_entries:
                    criterion_entries[cid] = []
                key = (finding.location, finding.note)
                if key not in {(e[0], e[1]) for e in criterion_entries[cid]}:
                    criterion_entries[cid].append(
                        (finding.location, finding.note, reviewer_label)
                    )

    sections: list[str] = []
    for cid, entries in criterion_entries.items():
        lines = [f"- {cid} UNMET | {e[0]} | {e[1]} (via {e[2]})"
                 for e in entries]
        sections.append(f"### {cid}\n" + "\n".join(lines))
    for reviewer_label, prose in prose_sections:
        sections.append(
            f"### {reviewer_label} (no structured findings)\n{prose}"
        )

    if not sections:
        return ""

    _TRIM_MARKER = " [trimmed]"
    remaining_budget = max_chars
    remaining_count = len(sections)
    result_parts: list[str] = []

    for section in sections:
        per_section = remaining_budget // remaining_count
        if len(section) <= per_section:
            result_parts.append(section)
            remaining_budget -= len(section)
        else:
            cut = max(0, per_section - len(_TRIM_MARKER))
            trimmed = section[:cut] + _TRIM_MARKER
            result_parts.append(trimmed)
            remaining_budget = max(0, remaining_budget - len(trimmed))
        remaining_count -= 1

    output = "\n\n".join(result_parts)
    return output[:max_chars]


# Serialises the debug-confirmation prompt so a reviewer panel's concurrent
# workers never show more than one prompt on the harness's terminal at once.
_CONFIRM_LOCK = threading.Lock()


def _read_yes_no(prompt: str) -> bool | None:
    """Read a y/n answer from stdin, re-prompting on anything else.

    Returns True/False for a recognisable yes/no, or None on end-of-input or
    an interrupt (Ctrl-D/Ctrl-C) -- the conservative "not decided" case.
    """
    while True:
        try:
            answer = input(prompt).strip().lower()
        except (EOFError, KeyboardInterrupt):
            return None
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        print("Please answer 'y' (yes) or 'n' (no).")


def confirm_missing_verdict(spec: Spec, reviewer_label: str, debug: bool,
                            debug_confirm: bool) -> bool | None:
    """Ask the developer, on the harness's own terminal, whether a debug-mode
    step that emitted no usable VERDICT actually passed.

    Only fires when ``debug_confirm`` is on, the run is in debug mode, and
    the harness's own stdin is a real terminal (``sys.stdin.isatty()``) -- an
    unattended run must never block waiting for input. Returns None whenever
    any of those don't hold, or when the developer gives no usable answer
    (end-of-input/interrupt); the caller then keeps today's conservative
    "missing verdict counts as not-met" behaviour. Debug mode is supervised
    by definition -- a developer is sitting at the terminal -- so this is the
    one place that's safe to ask directly instead of silently burning an
    attempt.
    """
    if not (debug_confirm and debug and sys.stdin.isatty()):
        return None
    prompt = (f"\n[{spec.id}] {reviewer_label} emitted no usable VERDICT line. "
              f"Did this step actually pass? [y/n] ")
    with _CONFIRM_LOCK:
        return _read_yes_no(prompt)


def _emit_verdict_event(*, lens: str | None, panel_index: int, panel_size: int,
                        passed: bool, raw_verdict: bool | None,
                        agent_ok: bool | None, debug_confirmed: bool,
                        feedback: str | None, log_path: Path,
                        unmet_criterion_ids: list[str], finding_count: int) -> None:
    """Emit one `verdict` event for a single acceptance reviewer. Never
    raises -- a failure here must never change what the reviewer returns."""
    try:
        telemetry.emit(
            "verdict",
            reviewer_kind="acceptance",
            lens=lens,
            panel_index=panel_index,
            panel_size=panel_size,
            passed=passed,
            raw_verdict=raw_verdict,
            agent_ok=agent_ok,
            debug_confirmed=debug_confirmed,
            feedback_chars=len(feedback or ""),
            log_path=str(log_path.resolve()),
            unmet_criterion_ids=unmet_criterion_ids,
            finding_count=finding_count,
        )
    except Exception:
        pass


def _log_debug_confirmation(log_path: Path, note: str) -> None:
    """Append the developer's debug-prompt decision to the step's own log, so
    a verdict supplied by a human is visible there rather than laundered into
    an ordinary reviewer PASS/FAIL."""
    try:
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"\n=== DEBUG VERDICT CONFIRMATION ===\n{note}\n")
    except OSError:
        pass


def _run_single_reviewer(spec: Spec, project_dir: Path, model: str,
                         bin: str, driver, log_path: Path,
                         timeout: int, lens: str | None,
                         debug: bool = False,
                         terminal: str | None = None,
                         debug_confirm: bool = False,
                         panel_index: int = 1,
                         panel_size: int = 1,
                         ) -> tuple[bool, str | None, bool | None]:
    """Run one reviewer. Returns (met, feedback, verdict), feedback untruncated.

    A reviewer that errors out or omits a clear verdict is treated as "not
    met" -- the conservative choice keeps a spec from passing on an
    ambiguous review. ``verdict`` is the raw three-state result of
    :func:`parse_verdict` (True/False/None), carried alongside ``met`` so a
    caller can report "no usable verdict emitted" distinctly from a genuine
    FAIL -- an errored agent also parses to None, since it left no VERDICT
    line either.

    With ``debug_confirm`` on (and only in debug mode, on a real terminal),
    a missing verdict is a chance to ask the developer directly instead of
    defaulting to "not met" -- see :func:`confirm_missing_verdict`. A verdict
    the reviewer itself gave (PASS or FAIL) is never second-guessed.

    Also emits one `verdict` telemetry event for this reviewer, carrying
    ``panel_index``/``panel_size`` (both default to 1 for a single-reviewer
    panel) and whether the debug-confirm prompt actually supplied an answer.
    """
    ok, result_text = invoke_agent(
        build_review_prompt(spec, lens), project_dir, model,
        access="read", bin=bin, driver=driver, log_path=log_path, timeout=timeout,
        debug=debug, terminal=terminal, stage="acceptance",
    )
    verdict = parse_verdict(result_text)
    debug_confirmed = False
    findings = parse_findings(result_text)
    finding_count = len(findings)
    unmet_criterion_ids = [f.criterion_id for f in findings if not f.met]

    if verdict is True:
        met, feedback = True, None
    else:
        feedback = (result_text or "").strip()
        if not ok:
            feedback = ("(the reviewer agent itself errored; see its log -- treating "
                        "the spec as not yet accepted)\n\n" + feedback)
        elif verdict is None:
            feedback = ("(the reviewer did not emit a clear VERDICT line; treating "
                        "the spec as not yet accepted)\n\n" + feedback)

        met = False
        if verdict is None:
            label = f"acceptance reviewer ({_lens_label(lens)})" if lens else "acceptance reviewer"
            confirmed = confirm_missing_verdict(spec, label, debug, debug_confirm)
            if confirmed is not None:
                debug_confirmed = True
                note = ("developer confirmed PASS at the debug prompt" if confirmed
                        else "developer confirmed FAIL at the debug prompt")
                _log_debug_confirmation(log_path, note)
                if confirmed:
                    met, feedback = True, None
                else:
                    feedback = f"({note})\n\n{feedback}"

    _emit_verdict_event(lens=_lens_label(lens) if lens else None,
                        panel_index=panel_index, panel_size=panel_size,
                        passed=met, raw_verdict=verdict, agent_ok=ok,
                        debug_confirmed=debug_confirmed, feedback=feedback,
                        log_path=log_path,
                        unmet_criterion_ids=unmet_criterion_ids,
                        finding_count=finding_count)
    return met, feedback, verdict


def _panel_log_path(log_path: Path, index: int) -> Path:
    return log_path.with_name(f"{log_path.stem}.r{index + 1}{log_path.suffix}")


def review_acceptance(spec: Spec, project_dir: Path, model: str,
                      bin: str, driver, log_path: Path,
                      max_chars: int = MAX_FAILURE_CHARS,
                      timeout: int = DEFAULT_AGENT_TIMEOUT,
                      panel_size: int = 1,
                      debug: bool = False,
                      terminal: str | None = None,
                      debug_confirm: bool = False,
                      ) -> tuple[bool, str | None, list[ReviewerVerdict]]:
    """Run the acceptance reviewer(s). Returns (met, feedback, verdicts).

    With ``panel_size`` 1 (the default), this runs exactly one reviewer, same
    as before. With a larger panel, the first reviewer (correctness lens) runs
    alone; the remaining reviewers run only when the first returns FAIL (or
    errors / emits no usable verdict). The overall verdict is PASS only when a
    majority of the reviewers that ran return PASS, so a lone dissenting first
    reviewer can still be overruled by the rest of the panel.

    ``met`` is (True, None) when the panel passes, else (False, feedback) where
    feedback aggregates the dissenting (FAIL) reviewers' findings, truncated to
    the same budget used for gate failures, ready to feed back to the coder.

    ``verdicts`` is one :class:`ReviewerVerdict` per reviewer that actually
    ran, in panel order. Reviewers that were never invoked (because the first
    reviewer passed) appear nowhere in this list and are not reported as passing.
    """
    panel_size = max(1, panel_size)

    def _task(i: int) -> tuple[bool, str | None, str | None, Path, bool | None]:
        lens = LENSES[i % len(LENSES)] if panel_size > 1 else None
        rlog = log_path if panel_size == 1 else _panel_log_path(log_path, i)
        try:
            ok, fb, verdict = _run_single_reviewer(spec, project_dir, model, bin,
                                                    driver, rlog, timeout, lens,
                                                    debug, terminal, debug_confirm,
                                                    panel_index=i + 1, panel_size=panel_size)
        except Exception as exc:
            ok, fb, verdict = False, f"(reviewer raised an unexpected exception: {exc})", None
            # _run_single_reviewer emits its own verdict event on every normal
            # path; an exception escaping it (or its setup) skips that, so the
            # panel's event count would fall short of panel_size without this.
            _emit_verdict_event(lens=_lens_label(lens) if lens else None,
                                panel_index=i + 1, panel_size=panel_size,
                                passed=ok, raw_verdict=verdict, agent_ok=False,
                                debug_confirmed=False, feedback=fb, log_path=rlog,
                                unmet_criterion_ids=[], finding_count=0)
        return ok, fb, _lens_label(lens) if lens else None, rlog, verdict

    if panel_size == 1:
        ok, fb, lens_label, rlog, verdict = _task(0)
        verdicts: list[ReviewerVerdict] = [
            ReviewerVerdict(lens=lens_label, passed=ok, log_path=rlog, verdict=verdict)
        ]
        feedbacks: list[str | None] = [fb]
    else:
        # Phase 1: run reviewer 0 first.  LENSES[0] is the correctness lens,
        # chosen deliberately as the first-pass gate (see LENSES ordering).
        first_ok, first_fb, first_lens, first_rlog, first_verdict = _task(0)
        first_rv = ReviewerVerdict(lens=first_lens, passed=first_ok,
                                   log_path=first_rlog, verdict=first_verdict)
        if first_ok:
            # Fast path: first reviewer passed; remaining reviewers are not invoked.
            return True, None, [first_rv]

        # Phase 2: first reviewer failed (or errored / emitted no usable verdict).
        # Run the remaining reviewers concurrently; their combined vote, together
        # with reviewer 0's FAIL, decides the final majority verdict.
        with ThreadPoolExecutor(max_workers=panel_size - 1) as executor:
            futures = [executor.submit(_task, i) for i in range(1, panel_size)]
        verdicts = [first_rv]
        feedbacks = [first_fb]
        # Collect in submission order so verdicts[i] always belongs to reviewer i.
        for fut in futures:
            ok2, fb2, lens2, rlog2, verdict2 = fut.result()
            verdicts.append(ReviewerVerdict(lens=lens2, passed=ok2,
                                            log_path=rlog2, verdict=verdict2))
            feedbacks.append(fb2)

    passes = sum(1 for v in verdicts if v.passed)
    if passes * 2 > len(verdicts):
        return True, None, verdicts

    dissenting = [(i, v, fb) for i, (v, fb) in enumerate(zip(verdicts, feedbacks))
                  if not v.passed]
    if panel_size == 1:
        fb = dissenting[0][2] or ""
        unmet = [f for f in parse_findings(fb) if not f.met]
        if not unmet:
            # No parseable findings: preserve today's tail-slice behaviour.
            return False, fb[-max_chars:], verdicts

    return False, _aggregate_dissenting_feedback(dissenting, max_chars), verdicts
