"""The file-structure gate.

A spec's ``## Files`` section is a partial project tree in which the entries the
coder is expected to change carry a tag -- ``ADD`` / ``MODIFY`` / ``DELETE`` /
``RENAME``. Its whole point is to stop the coder editing a *duplicate* of a file
instead of the intended one, or silently restructuring the project.

This module turns that plan into a *gate* -- a mix of a deterministic check and,
only when needed, a review agent:

1. Parse the tree into declared ``(path, tag)`` entries (computational).
2. Compare them against the coder's actual (uncommitted) changeset from git
   (computational). This yields concrete evidence: which declared files were
   satisfied, which were left untouched, and which files changed that the plan
   never mentioned.
3. If the evidence is clean (every declared entry satisfied, nothing undeclared
   changed) the gate passes for free -- no agent is spent.
4. Otherwise an independent structure reviewer -- read-only, on its own model,
   like the acceptance reviewer -- is handed that evidence plus the diff and
   decides PASS/FAIL. The agent owns the verdict because the tree is a
   *partial* map with a deliberate escape hatch (a needed-but-unlisted file is
   fine if the coder notes it), so not every deviation is a real violation.

A FAIL flows back into the next coding attempt exactly like a gate or
acceptance-review failure.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .agent import invoke_agent
from .config import DEFAULT_AGENT_TIMEOUT, MAX_FAILURE_CHARS
from .git import changed_paths
from .review import VERDICT_PREFIX, confirm_missing_verdict, parse_verdict
from .specs import Spec, select_sections, split_sections
from . import telemetry

VALID_TAGS = ("ADD", "MODIFY", "DELETE", "RENAME")

CONTEXT_TAG = "READ"

# The sections the structure reviewer actually judges. Files is required --
# in practice review_structure only ever calls the agent once a `## Files`
# plan with tags exists, but the fallback still guards against a spec whose
# heading this splitter fails to recognise.
_STRUCTURE_SECTIONS = ["goal", "files"]
_STRUCTURE_REQUIRED = {"files"}

# Characters that make up an ASCII tree's indentation prefix (box-drawing plus
# spaces). The filename begins at the first character that is none of these.
_PREFIX_CHARS = set(" │├└─|`+-")

_HEADING_RE = re.compile(r"^\s*##\s+Files\b", re.IGNORECASE)
_ANY_HEADING_RE = re.compile(r"^\s*##\s+\S")
_TAG_RE = re.compile(r"\s+--\s+(" + "|".join(VALID_TAGS) + r")\b")
_ANNOTATION_RE = re.compile(r"\s+(?:--\s|#)")


@dataclass
class FilesSection:
    """The parsed ``## Files`` tree.

    ``tagged`` is the list of ``(path, tag)`` the coder was told to change;
    ``all_paths`` is every file path the tree mentions (tagged or plain
    context), used so a change to a shown-but-untagged file is not mistaken for
    an undeclared surprise.
    """

    tagged: list[tuple[str, str]] = field(default_factory=list)
    all_paths: set[str] = field(default_factory=set)


@dataclass
class StructureReport:
    """The deterministic comparison of the plan against the real changeset."""

    satisfied: list[tuple[str, str]] = field(default_factory=list)
    # (path, tag, actual) -- actual is 'untouched' or the wrong status found.
    unmet: list[tuple[str, str, str]] = field(default_factory=list)
    # (path, status) -- changed but not mentioned in the plan.
    undeclared: list[tuple[str, str]] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        """No declared entry was missed and nothing undeclared changed."""
        return not self.unmet and not self.undeclared


def _extract_tree_lines(body: str) -> list[str] | None:
    """Return the lines inside the ``## Files`` section's first fenced block,
    or None if there is no such section or it has no fenced block."""
    lines = body.splitlines()
    start = next((i for i, ln in enumerate(lines) if _HEADING_RE.match(ln)), None)
    if start is None:
        return None

    # The section runs until the next '## ' heading (or end of body).
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if _ANY_HEADING_RE.match(lines[i]):
            end = i
            break

    fence_open = None
    for i in range(start + 1, end):
        if lines[i].lstrip().startswith("```"):
            fence_open = i
            break
    if fence_open is None:
        return None

    fence_close = None
    for i in range(fence_open + 1, end):
        if lines[i].lstrip().startswith("```"):
            fence_close = i
            break
    if fence_close is None:
        return None

    return lines[fence_open + 1:fence_close]


def _parse_tree_line(line: str) -> tuple[int, str, str | None] | None:
    """Parse one tree line into ``(depth, name, tag)``.

    ``depth`` is the nesting level (0 = root), derived from the indent width
    (each level is 4 columns). ``name`` keeps a trailing '/' for directories.
    ``tag`` is the change tag or None. Returns None for a blank/prefix-only
    line.
    """
    content_col = next((i for i, ch in enumerate(line)
                        if ch not in _PREFIX_CHARS), None)
    if content_col is None:
        return None  # blank or pure box-drawing
    depth = content_col // 4
    rest = line[content_col:]
    if rest.startswith("#"):
        return None  # a full-line comment inside the fence, not a file entry

    m = _TAG_RE.search(rest)
    tag = m.group(1).upper() if m else None
    name = _ANNOTATION_RE.split(rest, 1)[0].strip()
    if not name:
        return None
    return depth, name, tag


def parse_files_section(body: str) -> FilesSection | None:
    """Parse a spec body's ``## Files`` tree, or None if it has none.

    Reconstructs each entry's full path from the tree's indentation. Returns a
    :class:`FilesSection` (whose ``tagged`` may be empty if the tree carries no
    change tags).
    """
    tree = _extract_tree_lines(body)
    if tree is None:
        return None

    section = FilesSection()
    parents: list[str] = []  # parents[d] = directory name at depth d
    for line in tree:
        parsed = _parse_tree_line(line)
        if parsed is None:
            continue
        depth, name, tag = parsed
        name_clean = name.rstrip("/")
        ancestors = parents[:depth]
        full = "/".join([*ancestors, name_clean]) if name_clean else ""
        # Record this node as the directory for its depth, dropping any deeper
        # (now out-of-scope) ancestors from earlier branches.
        parents[:] = [*ancestors, name_clean]
        if not full:
            continue
        is_dir = name.endswith("/")
        if not is_dir:
            section.all_paths.add(full)
        if tag:
            section.tagged.append((full, tag))
    return section


def _tag_satisfied(tag: str, status: str | None) -> bool:
    """Whether the actual git ``status`` honours a declared ``tag``."""
    if status is None:
        return False
    if tag == "MODIFY":
        return status == "M"
    if tag == "ADD":
        return status == "A"
    if tag == "DELETE":
        return status == "D"
    if tag == "RENAME":
        return status in ("R", "D")
    return False


def compare(section: FilesSection, changeset: dict[str, str]) -> StructureReport:
    """Diff the declared plan against the actual changeset (deterministic)."""
    report = StructureReport()
    for path, tag in section.tagged:
        status = changeset.get(path)
        if _tag_satisfied(tag, status):
            report.satisfied.append((path, tag))
        else:
            report.unmet.append((path, tag, status or "untouched"))

    for path, status in sorted(changeset.items()):
        if path not in section.all_paths:
            report.undeclared.append((path, status))
    return report


def has_enforceable_structure(body: str) -> bool:
    """Whether a spec declares a ``## Files`` plan with at least one tag."""
    section = parse_files_section(body)
    return section is not None and bool(section.tagged)


_STATUS_WORD = {"A": "added", "M": "modified", "D": "deleted", "R": "renamed"}


def _render_report(report: StructureReport) -> str:
    """A compact, human-readable evidence table for the reviewer prompt."""
    lines: list[str] = []
    if report.satisfied:
        lines.append("Declared changes that were honoured:")
        lines += [f"  - {p}  ({t})" for p, t in report.satisfied]
    if report.unmet:
        lines.append("")
        lines.append("Declared changes NOT honoured (the plan said to touch "
                     "these, but the changeset does not match):")
        for p, t, actual in report.unmet:
            word = _STATUS_WORD.get(actual, actual)
            lines.append(f"  - {p}  (expected {t}, actual: {word})")
    if report.undeclared:
        lines.append("")
        lines.append("Files changed that the plan does NOT mention (may be "
                     "fine for a partial tree, or may be a duplicate / silent "
                     "restructuring -- judge each):")
        for p, status in report.undeclared:
            lines.append(f"  - {p}  ({_STATUS_WORD.get(status, status)})")
    return "\n".join(lines)


def build_structure_prompt(spec: Spec, report: StructureReport) -> str:
    body = select_sections(split_sections(spec.body), _STRUCTURE_SECTIONS,
                           required=_STRUCTURE_REQUIRED)
    if body is None:
        body = spec.body
    return "\n".join([
        "You are an automated STRUCTURE reviewer. A coding agent has just "
        "finished a spec, and all verification gates (lint/test/build) already "
        "passed. Your one job is to decide whether the coder followed the "
        "spec's `## Files` plan -- the partial project tree that tags which "
        "files to ADD, MODIFY, DELETE, or RENAME. This plan is an ENFORCED "
        "gate, not advisory.",
        "",
        "Its purpose is to stop two specific failures:",
        "  1. Editing (or creating) a duplicate file instead of the intended "
        "one -- e.g. a file tagged MODIFY was left untouched while a similar "
        "new file appeared elsewhere.",
        "  2. Silently restructuring the project -- moving/splitting code into "
        "places the plan never anticipated, without saying so.",
        "",
        "Entries tagged `-- READ` (or untagged directory/parent nodes) are "
        "shown only for orientation -- the coder reads or imports them but is "
        "not required to change them. Never FAIL because a `-- READ` file was, "
        "or wasn't, touched; judge only the ADD/MODIFY/DELETE/RENAME entries.",
        "",
        "The tree is a PARTIAL, best-effort map. A deviation is acceptable when "
        "it is clearly justified and the coder made the minimal necessary "
        "change (e.g. an unavoidable helper, a lockfile, generated output), "
        "especially if noted. FAIL only when the coder genuinely ignored the "
        "plan: a tagged file left untouched with its work duplicated elsewhere, "
        "or an unexplained restructuring. When unsure whether a deviation is "
        "benign, inspect the actual diff before deciding.",
        "",
        f"## Spec: {spec.id} — {spec.title}",
        "",
        body,
        "",
        "## Deterministic evidence (already computed from `git` for you)",
        _render_report(report),
        "",
        "## How to review",
        "- Inspect the real uncommitted changes with `git status` and "
        "`git diff HEAD`; the evidence above is a summary, the diff is truth.",
        "- Focus on the two failures above. Do NOT judge the acceptance "
        "criteria or code quality -- other reviewers own those.",
        "",
        "## Output format",
        "Briefly explain your reasoning, then, as the VERY LAST line, output "
        "exactly one of:",
        f"{VERDICT_PREFIX} PASS",
        f"{VERDICT_PREFIX} FAIL",
        "Output PASS if the coder honoured the plan (or every deviation is "
        "clearly justified). Output FAIL otherwise, and name each violation so "
        "the coder can fix it.",
    ])


def _emit_verdict_event(*, agent_invoked: bool, passed: bool,
                        raw_verdict: bool | None, agent_ok: bool | None,
                        debug_confirmed: bool, feedback: str | None,
                        log_path: Path | None) -> None:
    """Emit the one `verdict` event for the structure gate. Never raises --
    a failure here must never change what `review_structure` returns."""
    try:
        telemetry.emit(
            "verdict",
            reviewer_kind="structure",
            lens=None,
            panel_index=1,
            panel_size=1,
            passed=passed,
            raw_verdict=raw_verdict,
            agent_ok=agent_ok,
            agent_invoked=agent_invoked,
            debug_confirmed=debug_confirmed,
            feedback_chars=len(feedback or ""),
            log_path=str(log_path.resolve()) if log_path is not None else None,
        )
    except Exception:
        pass


def review_structure(spec: Spec, project_dir: Path, model: str,
                     bin: str, driver, log_path: Path,
                     max_chars: int = MAX_FAILURE_CHARS,
                     timeout: int = DEFAULT_AGENT_TIMEOUT,
                     debug: bool = False,
                     terminal: str | None = None,
                     debug_confirm: bool = False,
                     ) -> tuple[bool, str | None, bool | None]:
    """Run the structure gate. Returns ``(followed, feedback, verdict)``.

    ``(True, None, True)`` when there is nothing to enforce, when the
    deterministic check is clean (no agent spent), or when the reviewer
    returns PASS. Otherwise ``(False, feedback, verdict)`` where feedback is
    the evidence plus the reviewer's findings, truncated to the feedback
    budget and ready to feed back to the coder.

    ``verdict`` is the raw three-state result of :func:`parse_verdict`
    (True/False/None), carried alongside ``followed`` so a caller can report
    "no usable verdict emitted" distinctly from a genuine FAIL -- an errored
    agent also parses to None, since it left no VERDICT line either.

    With ``debug_confirm`` on (and only in debug mode, on a real terminal), a
    missing verdict is a chance to ask the developer directly instead of
    defaulting to "not followed" -- see :func:`confirm_missing_verdict` in
    `review.py`. A verdict the reviewer itself gave (PASS or FAIL) is never
    second-guessed.
    """
    section = parse_files_section(spec.body)
    if section is None or not section.tagged:
        return True, None, True  # nothing declared to enforce

    report = compare(section, changed_paths(project_dir))
    if report.clean:
        _emit_verdict_event(agent_invoked=False, passed=True, raw_verdict=True,
                            agent_ok=None, debug_confirmed=False, feedback=None,
                            log_path=None)
        return True, None, True  # deterministic pass -- no agent needed

    ok, result_text = invoke_agent(
        build_structure_prompt(spec, report), project_dir, model,
        access="read", bin=bin, driver=driver, log_path=log_path, timeout=timeout,
        debug=debug, terminal=terminal, stage="structure",
    )
    verdict = parse_verdict(result_text)
    debug_confirmed = False

    if verdict is True:
        followed, feedback = True, None
    else:
        evidence = _render_report(report)
        findings = (result_text or "").strip()
        if not ok:
            findings = ("(the structure reviewer agent itself errored; see its log "
                        "-- treating the structure as not yet followed)\n\n" + findings)
        elif verdict is None:
            findings = ("(the structure reviewer did not emit a clear VERDICT line; "
                        "treating the structure as not yet followed)\n\n" + findings)

        followed = False
        if verdict is None:
            confirmed = confirm_missing_verdict(spec, "structure reviewer", debug, debug_confirm)
            if confirmed is not None:
                debug_confirmed = True
                note = ("developer confirmed PASS at the debug prompt" if confirmed
                        else "developer confirmed FAIL at the debug prompt")
                try:
                    with open(log_path, "a", encoding="utf-8") as f:
                        f.write(f"\n=== DEBUG VERDICT CONFIRMATION ===\n{note}\n")
                except OSError:
                    pass
                if confirmed:
                    followed = True
                else:
                    findings = f"({note})\n\n{findings}"

        feedback = None if followed else f"{evidence}\n\n{findings}"

    _emit_verdict_event(agent_invoked=True, passed=followed, raw_verdict=verdict,
                        agent_ok=ok, debug_confirmed=debug_confirmed,
                        feedback=feedback, log_path=log_path)
    if followed:
        return True, None, verdict
    return False, feedback[-max_chars:], verdict
