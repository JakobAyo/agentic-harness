"""Prompt building + headless agent invocation via the active driver."""

from __future__ import annotations

import re
import time
from pathlib import Path

from . import telemetry
from ._subprocess import build_recorded_cmd, run_attached, run_capped, session_recorder
from .config import DEFAULT_AGENT_TIMEOUT, DEFAULT_TERMINAL, MAX_FAILURE_CHARS
from .specs import Spec


def _condense(text: str, limit: int) -> str:
    """Collapse whitespace and truncate to `limit` chars for a one-line summary."""
    flat = " ".join(text.split())
    if len(flat) <= limit:
        return flat
    return flat[:max(limit - 1, 0)] + "…"


# `_run_gates` in runner.py joins one section per failing gate with this
# separator. It is defined here, next to the renderer that splits on it, so
# neither module has to hardcode the other's format -- a report with no
# separator in it is just a one-section report and needs no special case.
GATE_SECTION_SEPARATOR = "\n\n---\n\n"

_TRUNCATION_MARKER = "[... truncated ...]\n"


def _distribute_budget(sizes: list[int], total_budget: int) -> list[int]:
    """Water-fill `total_budget` across `sizes`: a section that fits inside
    its fair share keeps its full size, and the leftover goes to the
    remaining (larger) sections' shares."""
    remaining_budget = max(total_budget, 0)
    remaining_count = len(sizes)
    budgets = [0] * len(sizes)
    for i in sorted(range(len(sizes)), key=lambda i: sizes[i]):
        share = remaining_budget // remaining_count
        budgets[i] = min(sizes[i], share)
        remaining_budget -= budgets[i]
        remaining_count -= 1
    return budgets


def _render_gate_section(section: str, budget: int) -> str:
    """Render one gate's `$ cmd\\n(exit N)\\n\\n<output>` section within
    `budget` chars, keeping the command/exit-code header intact and taking
    the tail of the output -- marked as truncated when it had to be cut."""
    if len(section) <= budget:
        return section
    header, sep, output = section.partition("\n\n")
    if not sep:
        return section[-budget:] if budget > 0 else ""
    avail = max(budget - len(header) - len(sep) - len(_TRUNCATION_MARKER), 0)
    tail = output[-avail:] if avail else ""
    return f"{header}{sep}{_TRUNCATION_MARKER}{tail}"


def _render_latest_report(report: str, budget: int) -> str:
    """Render the most recent attempt's report within `budget` chars. A
    multi-gate report (sections joined by `GATE_SECTION_SEPARATOR`) gets its
    budget split per gate so every failing gate survives; anything else
    (a single gate, or a structure/review failure) keeps today's behaviour
    of a plain tail."""
    sections = report.split(GATE_SECTION_SEPARATOR)
    if len(sections) <= 1:
        return report[-budget:]
    budgets = _distribute_budget([len(s) for s in sections], budget)
    rendered = [_render_gate_section(s, b) for s, b in zip(sections, budgets)]
    return GATE_SECTION_SEPARATOR.join(rendered)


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
        _render_latest_report(latest["report"], latest_budget),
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
        "than creating duplicates, and do not silently restructure. Entries tagged "
        "`-- READ` are files you read or import for context, not files to change. "
        "- Do NOT run git commands; the harness handles commits.",
    ]
    if failure_history:
        parts += _render_failure_history(failure_history, max_failure_chars)
    return "\n".join(parts)


_DEBUG_RESULT_NOTE = "ran in debug mode; see the interactive terminal session"
_DEBUG_UNCAPTURED_NOTE = (
    "ran in debug mode but the session could not be captured (install "
    "util-linux `script` to capture it); see the interactive terminal session"
)

# Strip terminal control sequences and carriage-return redraws from a
# recorded debug session so `parse_verdict` sees plain lines -- a TUI's
# `VERDICT: PASS` line survives even wrapped in colour codes or repeated by a
# redraw.
_OSC_RE = re.compile(r"\x1b\].*?(?:\x07|\x1b\\)", re.DOTALL)
_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_OTHER_ESC_RE = re.compile(r"\x1b[@-_]")


def _strip_session_control(text: str) -> str:
    text = _OSC_RE.sub("", text)
    text = _CSI_RE.sub("", text)
    text = _OTHER_ESC_RE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text


def _emit_agent_call(*, stage: str | None, access: str, model: str, ok: bool,
                     timed_out: bool, debug: bool, wall_ms: float,
                     returncode: int | None, prompt: str, result_text: str,
                     log_path: Path, usage: dict | None) -> None:
    """Emit one `agent_call` telemetry event. Never raises -- a failure here
    must never change what `invoke_agent` returns to its caller."""
    try:
        telemetry.emit(
            "agent_call",
            stage=stage,
            access=access,
            model=model,
            ok=ok,
            timed_out=timed_out,
            debug=debug,
            wall_ms=round(wall_ms),
            returncode=returncode,
            prompt_chars=len(prompt),
            prompt_template_hash=telemetry.prompt_template_hash(stage),
            result_chars=len(result_text or ""),
            log_path=str(log_path.resolve()),
            usage=usage,
        )
    except Exception:
        pass


def invoke_agent(prompt: str, project_dir: Path, model: str, *,
                 access: str, bin: str, driver, log_path: Path,
                 timeout: int = DEFAULT_AGENT_TIMEOUT,
                 log_composition: bool = False,
                 debug: bool = False,
                 terminal: str | None = None,
                 stage: str | None = None) -> tuple[bool, str]:
    """Run the active driver's agent. Returns (ok, result_text).

    `access` is a driver-neutral role ("write" or "read") that the driver
    maps onto whatever its own CLI uses to express it -- e.g. the claude
    driver's `--permission-mode`. `log_composition` prefixes the log with a
    one-line prompt-composition summary (total vs. failure-history size) --
    only meaningful for the coder prompt, which is the only one that grows a
    failure-history section.

    When `debug` is true, the driver's *interactive* command is opened in a
    new terminal (`terminal`, falling back to `DEFAULT_TERMINAL`) instead of
    being run headlessly and captured. The session is recorded to a
    transcript file beside `log_path`; the harness blocks until the session
    exits, then recovers the agent's real exit status from inside the
    terminal (the emulator's own exit code carries no information) and
    returns the transcript -- with escape sequences and redraws stripped --
    as `result_text`, so reviewers' `VERDICT:` lines are honoured exactly as
    in headless mode. When no session recorder is installed, this falls back
    to the old uncaptured launch.

    `stage` identifies which prompt template produced this call (e.g.
    "coder", "acceptance", "structure", "commit", "readme") for telemetry;
    after every completed call, exactly one `agent_call` telemetry event is
    emitted regardless of which of the three paths below was taken. This
    never affects what is returned.
    """
    composition_header = f"{_compose_summary(prompt)}\n\n" if log_composition else ""
    log_path.parent.mkdir(parents=True, exist_ok=True)

    if debug:
        interactive_cmd = driver.build_interactive_cmd(prompt, model, access, bin)
        recorder = session_recorder()

        if recorder is None:
            launch_cmd = [terminal or DEFAULT_TERMINAL, "-e"] + interactive_cmd
            t0 = time.monotonic()
            try:
                returncode = run_attached(launch_cmd, cwd=project_dir)
            except Exception:
                wall_ms = (time.monotonic() - t0) * 1000
                _emit_agent_call(stage=stage, access=access, model=model, ok=False,
                                 timed_out=False, debug=True, wall_ms=wall_ms,
                                 returncode=None, prompt=prompt, result_text="",
                                 log_path=log_path, usage=None)
                raise
            wall_ms = (time.monotonic() - t0) * 1000
            ok = returncode == 0
            log_path.write_text(
                f"{composition_header}=== DEBUG MODE ===\n"
                f"interactive command: {' '.join(launch_cmd)}\n"
                f"[session capture unavailable: no session recorder found; "
                f"install util-linux `script` to capture debug sessions]\n\n"
                f"=== PROMPT ===\n{prompt}\n\n[exit code: {returncode}]\n",
                encoding="utf-8",
            )
            # `returncode` here is the terminal emulator's own exit code, not
            # the agent's -- it carries no real information, so telemetry
            # records the agent's exit status as unknown.
            _emit_agent_call(stage=stage, access=access, model=model, ok=ok,
                             timed_out=False, debug=True, wall_ms=wall_ms,
                             returncode=None, prompt=prompt,
                             result_text=_DEBUG_UNCAPTURED_NOTE,
                             log_path=log_path, usage=None)
            return ok, _DEBUG_UNCAPTURED_NOTE

        transcript_path = log_path.with_suffix(".session.log")
        status_path = log_path.with_suffix(".status")
        session_cmd = build_recorded_cmd(
            interactive_cmd, transcript_path=transcript_path,
            status_path=status_path, recorder=recorder,
        )
        launch_cmd = [terminal or DEFAULT_TERMINAL, "-e"] + session_cmd
        t0 = time.monotonic()
        try:
            run_attached(launch_cmd, cwd=project_dir)
        except Exception:
            wall_ms = (time.monotonic() - t0) * 1000
            _emit_agent_call(stage=stage, access=access, model=model, ok=False,
                             timed_out=False, debug=True, wall_ms=wall_ms,
                             returncode=None, prompt=prompt, result_text="",
                             log_path=log_path, usage=None)
            raise
        wall_ms = (time.monotonic() - t0) * 1000

        have_transcript = transcript_path.exists() and transcript_path.stat().st_size > 0
        raw_transcript = (transcript_path.read_text(encoding="utf-8", errors="replace")
                          if have_transcript else "")

        agent_status = None
        if status_path.exists():
            status_text = status_path.read_text(encoding="utf-8").strip()
            if status_text.isdigit():
                agent_status = int(status_text)
            status_path.unlink()

        ok = have_transcript and agent_status == 0
        result_text = _strip_session_control(raw_transcript) if have_transcript else ""

        log_path.write_text(
            f"{composition_header}=== DEBUG MODE ===\n"
            f"interactive command: {' '.join(launch_cmd)}\n\n"
            f"=== PROMPT ===\n{prompt}\n\n"
            f"=== SESSION OUTPUT ===\n{result_text}\n\n"
            f"[exit code: {agent_status if agent_status is not None else 'unknown'}]\n",
            encoding="utf-8",
        )
        _emit_agent_call(stage=stage, access=access, model=model, ok=ok,
                         timed_out=False, debug=True, wall_ms=wall_ms,
                         returncode=agent_status, prompt=prompt,
                         result_text=result_text, log_path=log_path, usage=None)
        return ok, result_text

    cmd = driver.build_cmd(prompt, model, access, bin)
    t0 = time.monotonic()
    try:
        returncode, raw, err, timed_out = run_capped(cmd, cwd=project_dir, timeout=timeout)
        if timed_out:
            err += f"\n[HARNESS: agent killed after {timeout}s]"
        ok, result_text, usage = driver.parse_result(returncode, raw, timed_out, timeout)
    except Exception:
        wall_ms = (time.monotonic() - t0) * 1000
        _emit_agent_call(stage=stage, access=access, model=model, ok=False,
                         timed_out=False, debug=False, wall_ms=wall_ms,
                         returncode=None, prompt=prompt, result_text="",
                         log_path=log_path, usage=None)
        raise
    wall_ms = (time.monotonic() - t0) * 1000

    log_path.write_text(
        f"{composition_header}=== PROMPT ===\n{prompt}\n\n=== STDOUT ===\n{raw}\n\n"
        f"=== STDERR ===\n{err}\n\n[exit code: {returncode}]\n",
        encoding="utf-8",
    )
    _emit_agent_call(stage=stage, access=access, model=model, ok=ok,
                     timed_out=timed_out, debug=False, wall_ms=wall_ms,
                     returncode=returncode, prompt=prompt, result_text=result_text,
                     log_path=log_path, usage=usage)
    return ok, result_text
