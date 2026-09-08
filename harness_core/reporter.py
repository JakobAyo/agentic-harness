"""Terminal reporter: a single wrapper for all harness process output.

Every line the harness prints about a run -- the header, per-spec progress,
attempt/gate results, commits, and the final summary -- goes through a
`Reporter`. Centralizing output here keeps `runner.py` / `cli.py` focused on
control flow and gives a run one consistent, color-aware look.

Stdlib only. Color + box-drawing are emitted only to a TTY (honoring NO_COLOR
and FORCE_COLOR); otherwise output degrades to plain ASCII that stays readable
when piped to a file or CI log.
"""

from __future__ import annotations

import os
import sys
import time

# --------------------------------------------------------------------------- #
# Color / capability detection
# --------------------------------------------------------------------------- #

_CODES = {
    "reset": "\033[0m", "bold": "\033[1m", "dim": "\033[2m",
    "red": "\033[31m", "green": "\033[32m", "yellow": "\033[33m",
    "blue": "\033[34m", "magenta": "\033[35m", "cyan": "\033[36m",
}


def _color_enabled(stream) -> bool:
    """Whether to emit ANSI color to `stream` (NO_COLOR / FORCE_COLOR aware)."""
    if os.environ.get("NO_COLOR") is not None:
        return False
    force = os.environ.get("FORCE_COLOR")
    if force is not None:
        return force.lower() not in ("0", "", "false", "none")
    return hasattr(stream, "isatty") and stream.isatty()


def _fmt_dur(seconds: float) -> str:
    """Human-friendly duration: '0.4s', '12.0s', '1m 03s'."""
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, sec = divmod(int(round(seconds)), 60)
    return f"{minutes}m {sec:02d}s"


RULE_WIDTH = 68
TITLE_WIDTH = 40  # how wide spec titles get padded in the summary table


class Reporter:
    """Pretty-prints the lifecycle of a harness run to a single stream."""

    def __init__(self, stream=None, color: bool | None = None):
        self.stream = stream if stream is not None else sys.stdout
        self.fancy = _color_enabled(self.stream) if color is None else color
        self._run_start = time.monotonic()
        self._spec_start = time.monotonic()
        self._outcomes: list[dict] = []  # collected for the final summary

    # ----- low-level helpers ------------------------------------------- #

    def _c(self, text: str, *codes: str) -> str:
        if not self.fancy or not codes:
            return text
        prefix = "".join(_CODES[c] for c in codes if c in _CODES)
        return f"{prefix}{text}{_CODES['reset']}"

    def _w(self, text: str = "") -> None:
        print(text, file=self.stream)

    def _glyph(self, fancy: str, plain: str) -> str:
        return fancy if self.fancy else plain

    # ----- run-level --------------------------------------------------- #

    def run_header(self, n_specs: int, settings, gate_source: str | None = None) -> None:
        self._run_start = time.monotonic()
        rows = [
            ("", f"{n_specs} spec(s)"),
            ("project", str(settings.project_dir)),
            ("model", settings.coding_model),
            ("review", settings.review_model if settings.review_enabled else "off"),
            ("structure", "on" if settings.structure_gate_enabled else "off"),
            ("gates", gate_source or "auto"),
            ("attempts", f"up to {settings.max_attempts} per spec"),
            ("state", str(settings.state_dir)),
        ]
        plain = [f"{label:<10}{val}" if label else val for label, val in rows]
        title = " harness "
        col_w = max(max((len(p) for p in plain), default=0), len(title))
        inner = col_w + 2  # one space of padding on each side

        dash, lcorner, rcorner, lbot, rbot, bar = (
            ("─", "╭", "╮", "╰", "╯", "│") if self.fancy
            else ("-", "+", "+", "+", "+", "|"))
        head = dash + title  # e.g. "─ harness "
        top = lcorner + head + dash * (inner - len(head)) + rcorner
        bot = lbot + dash * inner + rbot

        self._w(self._c(top, "bold", "cyan"))
        for (label, val), text in zip(rows, plain):
            body = (self._c(f"{label:<10}", "dim") + val if label
                    else self._c(val, "bold"))
            pad = " " * (col_w - len(text))
            edge = self._c(bar, "cyan")
            self._w(f"{edge} {body}{pad} {edge}")
        self._w(self._c(bot, "cyan"))
        self._w()

    def run_passed(self) -> None:
        elapsed = _fmt_dur(time.monotonic() - self._run_start)
        mark = self._glyph("✅", "[OK]")
        self._w(self._c(f"\nAll specs passed {mark}", "bold", "green")
                + self._c(f"  ·  total {elapsed}", "dim"))

    def run_halted(self, spec_id: str) -> None:
        self._w(self._c(f"\nRun halted at {spec_id}.", "bold", "red")
                + self._c(" Fix and re-run to resume.", "dim"))

    def skills_synced(self, names: list[str]) -> None:
        mark = self._glyph("↦", "->")
        self._w(self._c(f"{mark} skills  ", "dim")
                + self._c(", ".join(names) + " → .claude/skills", "dim"))

    def warn(self, text: str) -> None:
        mark = self._glyph("⚠", "!")
        self._w(self._c(f"{mark} warning: ", "bold", "yellow") + self._c(text, "yellow"))

    # ----- per-spec ---------------------------------------------------- #

    def spec_header(self, spec, gates: list[str]) -> None:
        self._spec_start = time.monotonic()
        label = f" {spec.id} · {spec.title} "
        fill = max(0, RULE_WIDTH - len(label) - 3)
        rule = ("━━━" + self._c(label, "bold") + self._c("━" * fill, "dim")
                if self.fancy else "=== " + label.strip() + " " + "=" * fill)
        self._w("\n" + rule)
        gate_txt = ", ".join(gates) if gates else "(none)"
        self._w(self._c("   gates  ", "dim") + gate_txt)

    def spec_skipped(self, spec) -> None:
        mark = self._glyph("⊘", "-")
        self._w("\n" + self._c(f"{mark} SKIP  ", "dim")
                + f"{spec.id} · {spec.title}"
                + self._c("  (already passed, spec unchanged)", "dim"))
        self._outcomes.append(
            {"status": "skipped", "id": spec.id, "title": spec.title})

    def baseline_start(self) -> None:
        mark = self._glyph("◆", "*")
        self._w(self._c(f"   {mark} baseline", "magenta")
                + self._c(" · measuring pre-existing gate failures", "dim"))

    def baseline_result(self, failed_cmds: list[str]) -> None:
        if not failed_cmds:
            self._w(self._c("     no pre-existing failures", "dim"))
            return
        mark = self._glyph("⚠", "!")
        self._w(self._c(f"     {mark} pre-existing failure(s), not counted against "
                        "this spec: ", "yellow")
                + ", ".join(failed_cmds))

    def baseline_skipped(self, reason: str) -> None:
        mark = self._glyph("⚠", "!")
        self._w(self._c(f"   {mark} baseline skipped ", "bold", "yellow")
                + self._c(f"({reason}) -- every gate failure counts as usual", "yellow"))

    def attempt_start(self, attempt: int, total: int, model: str) -> None:
        mark = self._glyph("⟳", ">")
        self._w(self._c(f"   {mark} attempt {attempt}/{total}", "bold", "blue")
                + self._c(f" · {model}", "dim"))

    def model_done(self, ok: bool, elapsed: float, log_path) -> None:
        if ok:
            self._w(self._c(f"     model finished in {_fmt_dur(elapsed)}", "dim"))
        else:
            mark = self._glyph("!", "!")
            self._w(self._c(f"     {mark} claude reported an error", "yellow")
                    + self._c(f" (see {log_path})", "dim"))

    def verify_result(self, cmd: str, ok: bool, code: int,
                      elapsed: float, log_path) -> None:
        dur = self._c(f"({_fmt_dur(elapsed)})", "dim")
        if ok:
            mark = self._c(self._glyph("✓", "ok"), "green")
            self._w(f"     {mark} {cmd}  {dur}")
        else:
            mark = self._c(self._glyph("✗", "X"), "red")
            arrow = self._glyph("→", "->")
            self._w(f"     {mark} {self._c(cmd, 'red')}  {dur} "
                    f"(exit {code}) {arrow} {log_path}")

    def review_start(self, model: str, panel_size: int = 1) -> None:
        mark = self._glyph("◆", "*")
        line = (self._c(f"     {mark} acceptance review", "magenta")
                + self._c(f" · {model}", "dim"))
        if panel_size > 1:
            line += self._c(f" · panel of {panel_size}", "dim")
        self._w(line)

    def review_panel(self, verdicts) -> None:
        """Per-lens ✓/✗/! lines for a multi-reviewer panel, nested under the
        review header. No-op for a lone reviewer (nothing with a distinct lens
        to break down); failing lenses point at their own reviewer log. A lens
        whose reviewer emitted no usable VERDICT line is called out
        distinctly (!) from one that genuinely returned FAIL (✗).
        """
        lensed = [v for v in verdicts if v.lens]
        if len(lensed) < 2:
            return
        arrow = self._glyph("→", "->")
        for v in lensed:
            if v.passed:
                mark = self._c(self._glyph("✓", "ok"), "green")
                self._w(f"       {mark} {v.lens}")
            elif v.verdict is None:
                mark = self._c(self._glyph("!", "!"), "yellow")
                label = self._c(f"{v.lens} — no verdict emitted", "yellow")
                self._w(f"       {mark} {label}  {arrow} {v.log_path}")
            else:
                mark = self._c(self._glyph("✗", "X"), "red")
                self._w(f"       {mark} {self._c(v.lens, 'red')}  {arrow} {v.log_path}")

    def review_result(self, met: bool, elapsed: float, log_path, verdicts=None) -> None:
        verdicts = verdicts or []
        is_panel = sum(1 for v in verdicts if v.lens) >= 2
        detail = _fmt_dur(elapsed)
        if is_panel:
            passed = sum(1 for v in verdicts if v.passed)
            detail += f" · {passed}/{len(verdicts)} passed"
        dur = self._c(f"({detail})", "dim")
        if met:
            mark = self._c(self._glyph("✓", "ok"), "green")
            self._w(f"     {mark} acceptance criteria met  {dur}")
            return
        # A lone reviewer's raw verdict decides whether this was a genuine
        # FAIL or a broken output channel (no VERDICT line at all); a panel's
        # failing lenses already carry that distinction above, per-lens.
        no_verdict = (not is_panel and verdicts and verdicts[0].verdict is None)
        if no_verdict:
            mark = self._c(self._glyph("!", "!"), "yellow")
            line = f"     {mark} {self._c('acceptance reviewer emitted no verdict', 'yellow')}  {dur}"
        else:
            mark = self._c(self._glyph("✗", "X"), "red")
            line = f"     {mark} {self._c('acceptance criteria NOT met', 'red')}  {dur}"
        # A panel's failing lenses already carry their own logs above; only
        # a lone reviewer needs the summary line to point at its log.
        if not is_panel:
            arrow = self._glyph("→", "->")
            line += f" {arrow} {log_path}"
        self._w(line)

    def structure_start(self, model: str) -> None:
        mark = self._glyph("◆", "*")
        self._w(self._c(f"     {mark} structure gate", "magenta")
                + self._c(f" · {model}", "dim"))

    def structure_result(self, followed: bool, elapsed: float, log_path,
                         verdict: bool | None = False) -> None:
        """``verdict`` is the reviewer's raw three-state result (True/False/
        None); when it is None the reviewer left no usable VERDICT line at
        all, which is reported distinctly from a genuine "NOT followed".
        """
        dur = self._c(f"({_fmt_dur(elapsed)})", "dim")
        arrow = self._glyph("→", "->")
        if followed:
            mark = self._c(self._glyph("✓", "ok"), "green")
            self._w(f"     {mark} file structure followed  {dur}")
        elif verdict is None:
            mark = self._c(self._glyph("!", "!"), "yellow")
            self._w(f"     {mark} {self._c('structure reviewer emitted no verdict', 'yellow')}  "
                    f"{dur} {arrow} {log_path}")
        else:
            mark = self._c(self._glyph("✗", "X"), "red")
            self._w(f"     {mark} {self._c('file structure NOT followed', 'red')}  "
                    f"{dur} {arrow} {log_path}")

    def committed(self, sha: str | None) -> None:
        dot = self._glyph("●", "*")
        if sha:
            self._w(self._c(f"   {dot} committed  ", "dim")
                    + self._c(sha[:12], "yellow"))
        else:
            self._w(self._c(f"   {dot} nothing to commit", "dim"))

    def commit_uncommitted(self, log_path) -> None:
        """The commit step made no commit while the working tree is still
        dirty -- distinct from `committed(None)`'s genuine "nothing to
        commit". This is the case that fails the attempt, so it warns rather
        than fading into the dim "nothing to commit" line.
        """
        mark = self._glyph("⚠", "!")
        arrow = self._glyph("→", "->")
        self._w(self._c(f"   {mark} work NOT committed", "bold", "yellow")
                + self._c(f" (working tree still dirty)  {arrow} {log_path}",
                         "yellow"))

    def commit_skipped(self) -> None:
        self._w(self._c("   ! git commit skipped (project dir is not a git repo)",
                        "yellow"))

    def feature_docs_updated(self, branch: str, sha: str | None) -> None:
        dot = self._glyph("●", "*")
        if sha:
            self._w(self._c(f"\n{dot} docs updated for {branch}  ", "dim")
                    + self._c(sha[:12], "yellow"))
        else:
            self._w(self._c(f"\n{dot} docs unchanged for {branch}", "dim"))

    def feature_merged(self, branch: str, into: str, sha: str | None = None) -> None:
        dot = self._glyph("●", "*")
        arrow = self._glyph("→", "->")
        line = self._c(f"{dot} merged {branch} {arrow} {into}  ", "dim")
        if sha:
            line += self._c(sha[:12], "yellow")
        self._w(line)

    def spec_passed(self, spec, attempts: int) -> None:
        elapsed = time.monotonic() - self._spec_start
        mark = self._c(self._glyph("✓", "[OK]"), "bold", "green")
        self._w(f"   {mark} "
                + self._c(f"PASSED · {spec.id}", "bold", "green")
                + self._c(f" · {attempts} attempt(s) · {_fmt_dur(elapsed)}", "dim"))
        self._outcomes.append({"status": "passed", "id": spec.id,
                               "title": spec.title, "attempts": attempts,
                               "elapsed": elapsed})

    def spec_stalled(self, spec, attempts: int, streak: int, log_base) -> None:
        """A spec aborted early because the coder stopped making progress:
        `streak` consecutive attempts each changed no files and repeated
        (near-)identically the previous attempt's failure (see
        runner.STALL_THRESHOLD_ATTEMPTS). Reported distinctly from
        `spec_failed`'s "exhausted every attempt" so a human scanning run
        output can tell a stuck coder from one that kept trying different
        things and simply ran out of attempts.
        """
        elapsed = time.monotonic() - self._spec_start
        mark = self._c(self._glyph("✗", "[STALL]"), "bold", "red")
        self._w(f"   {mark} "
                + self._c(f"STALL · {spec.id}", "bold", "red")
                + self._c(f" · coder stopped making progress "
                          f"({streak} consecutive attempts, no files changed, "
                          f"same failure repeated)", "dim"))
        self._w(self._c(f"     aborted after {attempts} attempt(s) · logs: {log_base}",
                        "dim"))
        self._outcomes.append({"status": "stalled", "id": spec.id,
                               "title": spec.title, "attempts": attempts,
                               "elapsed": elapsed})

    def spec_failed(self, spec, attempts: int, log_base) -> None:
        elapsed = time.monotonic() - self._spec_start
        mark = self._c(self._glyph("✗", "[FAIL]"), "bold", "red")
        self._w(f"   {mark} "
                + self._c(f"HALT · {spec.id}", "bold", "red")
                + self._c(f" · still failing after {attempts} attempt(s)", "dim"))
        self._w(self._c(f"     logs: {log_base}", "dim"))
        self._outcomes.append({"status": "failed", "id": spec.id,
                               "title": spec.title, "attempts": attempts,
                               "elapsed": elapsed})

    # ----- summary ----------------------------------------------------- #

    def summary(self) -> None:
        if not self._outcomes:
            return
        self._w("\n" + self._c("Summary", "bold"))
        glyphs = {
            "passed": (self._glyph("✓", "ok"), "green"),
            "failed": (self._glyph("✗", "X"), "red"),
            "stalled": (self._glyph("✗", "X"), "red"),
            "skipped": (self._glyph("⊘", "-"), "dim"),
        }
        for o in self._outcomes:
            g, col = glyphs.get(o["status"], ("?", "dim"))
            title = o["title"]
            if len(title) > TITLE_WIDTH:
                title = title[:TITLE_WIDTH - 1] + "…"
            row = f"  {self._c(g, col)} {o['id']:<6} {title:<{TITLE_WIDTH}}  "
            if o["status"] == "skipped":
                row += self._c("skipped", "dim")
            else:
                tail = f"{o['attempts']} att · {_fmt_dur(o['elapsed'])}"
                if o["status"] == "failed":
                    tail = self._c("failed · " + tail, "red")
                elif o["status"] == "stalled":
                    tail = self._c("stalled · " + tail, "red")
                else:
                    tail = self._c(tail, "dim")
                row += tail
            self._w(row)

    # ----- non-run commands (--list / --dry-run) ----------------------- #

    def spec_list(self, specs, state) -> None:
        self._w(self._c(f"{'STATUS':<10} {'ID':<12} TITLE", "bold"))
        colors = {"passed": "green", "failed": "red",
                  "changed": "yellow", "pending": "dim"}
        for t in specs:
            status = state.status_of(t)
            self._w(f"{self._c(f'{status:<10}', colors.get(status, 'dim'))} "
                    f"{t.id:<12} {t.title}")

    def dry_run(self, rows: list[tuple]) -> None:
        """rows: (action, spec_id, status, gates) tuples."""
        for action, tid, status, gates in rows:
            col = "dim" if action.startswith("SKIP") else "blue"
            self._w(f"  [{self._c(action, col)}] {tid} "
                    + self._c(f"({status})", "dim")
                    + f" gates={gates}")
