"""Unit tests for `harness_core.review` -- the acceptance-criteria reviewer.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from harness_core.driver import ClaudeDriver
from harness_core.review import build_review_prompt, parse_verdict, review_acceptance
from harness_core.specs import Spec

_SPEC = Spec(id="S-000", title="dummy", verify=None, body="body",
            path=Path("/tmp/dummy.md"), content_hash="deadbeef")

_FULL_BODY = """\
## Goal (functional)

GOAL_MARKER text.

## Acceptance Criteria (functional)

- [ ] AC_MARKER one.

## Out of Scope

- OOS_MARKER.

## Files (technical — enforced by the structure gate)

```text
src/
└── a.ts        -- MODIFY   FILES_MARKER
```

## Implementation Notes (technical — advisory)

IMPL_MARKER details.
"""


def _fake_run_capped_for(verdicts):
    """Build a run_capped side_effect that maps responses to reviewers by lens.

    Each entry is (ok, result_text); `ok` drives the JSON `is_error` flag.
    For a panel (len > 1) each entry is keyed to the reviewer by detecting the
    LENSES label in the prompt embedded in ``cmd`` — safe under concurrent
    execution where call order is nondeterministic. For a single reviewer
    (no lens) the sole entry is returned directly.
    """
    from harness_core.review import LENSES

    if len(verdicts) == 1:
        ok, text = verdicts[0]

        def fake_single(cmd, **kwargs):
            raw = json.dumps({"result": text, "is_error": not ok})
            return 0, raw, "", False

        return fake_single

    # reviewer i uses LENSES[i % len(LENSES)]; map label -> (ok, text).
    lens_map = {
        LENSES[i % len(LENSES)].split(" -- ", 1)[0].strip(): entry
        for i, entry in enumerate(verdicts)
    }

    def fake_run_capped(cmd, **kwargs):
        # The prompt is the argument after "-p" in cmd.
        prompt = ""
        for j, arg in enumerate(cmd):
            if arg == "-p" and j + 1 < len(cmd):
                prompt = cmd[j + 1]
                break
        for label, (ok, text) in lens_map.items():
            if label in prompt:
                raw = json.dumps({"result": text, "is_error": not ok})
                return 0, raw, "", False
        # Fallback: no lens matched (should not happen in a well-formed test).
        ok, text = verdicts[0]
        raw = json.dumps({"result": text, "is_error": not ok})
        return 0, raw, "", False

    return fake_run_capped


class BuildReviewPromptTests(unittest.TestCase):
    def test_prompt_includes_functional_sections_but_excludes_files_and_notes(self):
        spec = Spec(id="S-000", title="dummy", verify=None, body=_FULL_BODY,
                    path=Path("/tmp/dummy.md"), content_hash="deadbeef")
        prompt = build_review_prompt(spec)

        self.assertIn("GOAL_MARKER", prompt)
        self.assertIn("AC_MARKER", prompt)
        self.assertIn("OOS_MARKER", prompt)
        self.assertNotIn("FILES_MARKER", prompt)
        self.assertNotIn("IMPL_MARKER", prompt)

    def test_missing_acceptance_criteria_heading_falls_back_to_full_body(self):
        body = "## Goal\n\nGOAL_MARKER.\n\n## Implementation Notes\n\nIMPL_MARKER.\n"
        spec = Spec(id="S-000", title="dummy", verify=None, body=body,
                    path=Path("/tmp/dummy.md"), content_hash="deadbeef")
        prompt = build_review_prompt(spec)

        self.assertIn("GOAL_MARKER", prompt)
        self.assertIn("IMPL_MARKER", prompt)


class ParseVerdictTests(unittest.TestCase):
    def test_plain_pass(self):
        self.assertTrue(parse_verdict("looks good\nVERDICT: PASS"))

    def test_plain_fail(self):
        self.assertFalse(parse_verdict("missing X\nVERDICT: FAIL"))

    def test_none_when_no_verdict_line(self):
        self.assertIsNone(parse_verdict("no verdict here, just notes"))

    def test_none_input_does_not_raise(self):
        self.assertIsNone(parse_verdict(None))

    def test_empty_string_does_not_raise(self):
        self.assertIsNone(parse_verdict(""))

    # -- prefix decoration --------------------------------------------------

    def test_bold_prefix(self):
        self.assertTrue(parse_verdict("**VERDICT: PASS**"))

    def test_heading_prefix(self):
        self.assertTrue(parse_verdict("## VERDICT: PASS"))

    def test_blockquote_prefix(self):
        self.assertTrue(parse_verdict("> VERDICT: PASS"))

    def test_unordered_list_prefix(self):
        self.assertTrue(parse_verdict("- VERDICT: PASS"))

    def test_inline_code_prefix(self):
        self.assertTrue(parse_verdict("`VERDICT: PASS`"))

    def test_ordered_list_prefix(self):
        self.assertTrue(parse_verdict("1. VERDICT: PASS"))

    # -- label/value decoration ----------------------------------------------

    def test_bold_label(self):
        self.assertTrue(parse_verdict("**VERDICT:** PASS"))

    def test_bold_value(self):
        self.assertTrue(parse_verdict("VERDICT: **PASS**"))

    def test_no_space_before_value(self):
        self.assertTrue(parse_verdict("VERDICT:PASS"))

    def test_space_before_colon(self):
        self.assertTrue(parse_verdict("VERDICT : PASS"))

    def test_trailing_punctuation(self):
        self.assertTrue(parse_verdict("VERDICT: PASS."))

    def test_emoji_between_label_and_value(self):
        self.assertTrue(parse_verdict("VERDICT: ✅ PASS"))

    def test_passed_word_variant(self):
        self.assertTrue(parse_verdict("VERDICT: PASSED"))

    def test_failed_word_variant(self):
        self.assertFalse(parse_verdict("VERDICT: FAILED"))

    def test_arbitrary_combination_of_decorations(self):
        self.assertTrue(parse_verdict("1. **VERDICT:** ✅ PASSED."))

    # -- non-regression -------------------------------------------------------

    def test_last_verdict_wins(self):
        self.assertTrue(parse_verdict("VERDICT: FAIL\nmore notes\nVERDICT: PASS"))

    def test_prose_mention_of_verdict_does_not_override_earlier_real_verdict(self):
        text = "VERDICT: PASS\nThe final verdict: still under discussion.\n"
        self.assertTrue(parse_verdict(text))

    def test_line_with_both_pass_and_fail_tokens_is_ambiguous(self):
        self.assertIsNone(parse_verdict("VERDICT: PASS or FAIL, unclear"))

    def test_ambiguous_line_overrides_earlier_real_verdict(self):
        text = "VERDICT: PASS\nVERDICT: PASS or FAIL, unclear"
        self.assertIsNone(parse_verdict(text))


class ReviewAccessRoleTests(unittest.TestCase):
    def test_reviewer_command_uses_read_only_mode_not_accept_edits(self):
        spec = Spec(id="S-000", title="dummy", verify=None, body="body",
                    path=Path("/tmp/dummy.md"), content_hash="deadbeef")
        fake_response = json.dumps({"result": "looks good\nVERDICT: PASS"})
        recorded_cmds: list[list[str]] = []

        def fake_run_capped(cmd, **kwargs):
            recorded_cmds.append(cmd)
            return 0, fake_response, "", False

        driver = ClaudeDriver()
        with patch("harness_core.agent.run_capped", side_effect=fake_run_capped):
            review_acceptance(
                spec, Path("/tmp/project"), "claude-opus-4-8",
                "claude", driver, Path("/tmp/log.txt"),
            )

        self.assertEqual(len(recorded_cmds), 1)
        cmd = recorded_cmds[0]
        self.assertIn("--permission-mode", cmd)
        mode_idx = cmd.index("--permission-mode") + 1
        self.assertEqual(cmd[mode_idx], driver.permission_modes["read"])
        self.assertNotIn(driver.permission_modes["write"], cmd)


class ReviewPanelMajorityTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.log_path = Path(self._tmpdir.name) / "attempt-1.review.log"

    def _run(self, verdicts, panel_size):
        with patch("harness_core.agent.run_capped",
                   side_effect=_fake_run_capped_for(verdicts)):
            return review_acceptance(
                _SPEC, Path("/tmp/project"), "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path,
                panel_size=panel_size,
            )

    def test_panel_size_one_pass_matches_single_reviewer(self):
        ok, feedback, _ = self._run([(True, "looks good\nVERDICT: PASS")], panel_size=1)
        self.assertTrue(ok)
        self.assertIsNone(feedback)

    def test_panel_size_one_fail_matches_single_reviewer(self):
        ok, feedback, _ = self._run([(True, "missing X\nVERDICT: FAIL")], panel_size=1)
        self.assertFalse(ok)
        self.assertIn("missing X", feedback)

    def test_majority_pass_wins_over_one_dissenter(self):
        ok, feedback, _ = self._run([
            (True, "all good\nVERDICT: PASS"),
            (True, "fine\nVERDICT: PASS"),
            (True, "unique-fail-A\nVERDICT: FAIL"),
        ], panel_size=3)
        self.assertTrue(ok)
        self.assertIsNone(feedback)

    def test_majority_fail_aggregates_every_dissenting_reviewer(self):
        ok, feedback, _ = self._run([
            (True, "ok\nVERDICT: PASS"),
            (True, "unique-fail-A\nVERDICT: FAIL"),
            (True, "unique-fail-B\nVERDICT: FAIL"),
        ], panel_size=3)
        self.assertFalse(ok)
        self.assertIn("unique-fail-A", feedback)
        self.assertIn("unique-fail-B", feedback)

    def test_tie_resolves_to_fail(self):
        ok, _, _ = self._run([
            (True, "all good\nVERDICT: PASS"),
            (True, "missing X\nVERDICT: FAIL"),
        ], panel_size=2)
        self.assertFalse(ok)

    def test_errored_or_ambiguous_reviewer_counts_as_fail_in_tally(self):
        ok, feedback, _ = self._run([
            (True, "unique-fail-A\nVERDICT: FAIL"),
            (False, "boom, no verdict line"),  # errored -> conservative FAIL
            (True, "ok\nVERDICT: PASS"),
        ], panel_size=3)
        self.assertFalse(ok)
        self.assertIn("unique-fail-A", feedback)
        self.assertIn("boom, no verdict line", feedback)
        self.assertIn("reviewer agent itself errored", feedback)


class ReviewPanelVerdictTests(unittest.TestCase):
    """The per-reviewer breakdown returned for verbose reporting."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.log_path = Path(self._tmpdir.name) / "attempt-1.review.log"

    def _run(self, verdicts, panel_size):
        with patch("harness_core.agent.run_capped",
                   side_effect=_fake_run_capped_for(verdicts)):
            return review_acceptance(
                _SPEC, Path("/tmp/project"), "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path,
                panel_size=panel_size,
            )

    def test_panel_verdicts_label_each_lens_and_its_pass_fail(self):
        _, _, verdicts = self._run([
            (True, "ok\nVERDICT: PASS"),
            (True, "bad\nVERDICT: FAIL"),
            (True, "ok\nVERDICT: PASS"),
        ], panel_size=3)
        self.assertEqual([v.lens for v in verdicts],
                         ["correctness", "test quality", "scope"])
        self.assertEqual([v.passed for v in verdicts], [True, False, True])

    def test_panel_verdict_log_paths_are_per_reviewer(self):
        _, _, verdicts = self._run([
            (True, "bad\nVERDICT: FAIL"),
            (True, "bad\nVERDICT: FAIL"),
        ], panel_size=2)
        names = [v.log_path.name for v in verdicts]
        self.assertEqual(names, ["attempt-1.review.r1.log", "attempt-1.review.r2.log"])

    def test_single_reviewer_verdict_has_no_lens_and_uses_base_log(self):
        _, _, verdicts = self._run([(True, "ok\nVERDICT: PASS")], panel_size=1)
        self.assertEqual(len(verdicts), 1)
        self.assertIsNone(verdicts[0].lens)
        self.assertEqual(verdicts[0].log_path, self.log_path)

    def test_verdict_field_carries_the_raw_three_state_result(self):
        # PASS and a genuine FAIL both carry their parsed verdict through...
        _, _, verdicts = self._run([
            (True, "ok\nVERDICT: PASS"),
            (True, "bad\nVERDICT: FAIL"),
            (True, "ok\nVERDICT: PASS"),
        ], panel_size=3)
        self.assertEqual([v.verdict for v in verdicts], [True, False, True])

    def test_no_usable_verdict_is_distinct_from_a_genuine_fail(self):
        # ...but a reviewer that never emits a VERDICT line -- whether it
        # errored or just forgot to vote -- carries verdict=None, distinct
        # from `passed=False`, which both cases also set.
        _, _, verdicts = self._run([
            (True, "unique-fail-A\nVERDICT: FAIL"),
            (False, "boom, no verdict line"),
            (True, "rambling notes, no verdict either"),
        ], panel_size=3)
        self.assertEqual([v.passed for v in verdicts], [False, False, False])
        self.assertEqual([v.verdict for v in verdicts], [False, None, None])


class ReviewPanelConcurrencyTests(unittest.TestCase):
    """Verify that a panel's reviewers run concurrently and results stay ordered."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.log_path = Path(self._tmpdir.name) / "attempt-1.review.log"

    def test_panel_runs_concurrently(self):
        """A 3-way barrier that all reviewers must reach would deadlock under
        sequential execution but completes when reviewers run concurrently."""
        import threading

        barrier = threading.Barrier(3, timeout=5)

        def fake_barrier_run_capped(cmd, **kwargs):
            barrier.wait()
            return 0, json.dumps({"result": "ok\nVERDICT: PASS", "is_error": False}), "", False

        with patch("harness_core.agent.run_capped", side_effect=fake_barrier_run_capped):
            ok, _, verdicts = review_acceptance(
                _SPEC, Path("/tmp/project"), "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path,
                panel_size=3,
            )
        self.assertTrue(ok)
        self.assertEqual(len(verdicts), 3)

    def test_panel_verdicts_stay_in_panel_order_when_reviewers_finish_out_of_order(self):
        """Reviewer 0 finishes last; verdicts must still be in panel order."""
        import threading

        r1_done = threading.Event()
        r2_done = threading.Event()

        def fake_ordered_run_capped(cmd, **kwargs):
            prompt = ""
            for j, arg in enumerate(cmd):
                if arg == "-p" and j + 1 < len(cmd):
                    prompt = cmd[j + 1]
                    break
            if "correctness" in prompt:
                # r0 waits for r1 and r2 to signal completion first
                r1_done.wait(timeout=5)
                r2_done.wait(timeout=5)
                return (0, json.dumps({"result": "r0-pass\nVERDICT: PASS",
                                       "is_error": False}), "", False)
            elif "test quality" in prompt:
                r1_done.set()
                return (0, json.dumps({"result": "r1-fail\nVERDICT: FAIL",
                                       "is_error": False}), "", False)
            else:  # scope
                r2_done.set()
                return (0, json.dumps({"result": "r2-pass\nVERDICT: PASS",
                                       "is_error": False}), "", False)

        with patch("harness_core.agent.run_capped", side_effect=fake_ordered_run_capped):
            _, _, verdicts = review_acceptance(
                _SPEC, Path("/tmp/project"), "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path,
                panel_size=3,
            )

        # Despite finishing in order r2, r1, r0 — verdicts stay in panel order.
        self.assertEqual([v.lens for v in verdicts], ["correctness", "test quality", "scope"])
        self.assertEqual([v.passed for v in verdicts], [True, False, True])


class DebugModeReviewTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.log_path = Path(self._tmpdir.name) / "attempt-1.review.log"

    def test_single_reviewer_debug_uses_interactive_path(self):
        """With debug=True and panel_size=1, run_attached is called, run_capped is not."""
        with patch("harness_core.agent.run_capped") as capped, \
             patch("harness_core.agent.run_attached", return_value=0) as attached:
            review_acceptance(
                _SPEC, Path("/tmp/project"), "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path,
                panel_size=1, debug=True, terminal="test-terminal",
            )
        capped.assert_not_called()
        attached.assert_called_once()

    def test_panel_reviewers_each_open_their_own_terminal(self):
        """With debug=True and panel_size=2, each reviewer opens its own terminal."""
        with patch("harness_core.agent.run_capped") as capped, \
             patch("harness_core.agent.run_attached", return_value=0) as attached:
            review_acceptance(
                _SPEC, Path("/tmp/project"), "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path,
                panel_size=2, debug=True, terminal="test-terminal",
            )
        capped.assert_not_called()
        self.assertEqual(attached.call_count, 2)


class DebugConfirmPromptTests(unittest.TestCase):
    """Spec S-012: an opt-in prompt that lets a developer confirm a debug-mode
    step's outcome when the reviewer itself left no usable VERDICT line."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.log_path = Path(self._tmpdir.name) / "attempt-1.review.log"
        self.log_path.write_text("", encoding="utf-8")

    def _run(self, result_text="rambling, forgot to vote", debug=True,
             debug_confirm=True, panel_size=1):
        with patch("harness_core.review.invoke_agent",
                   return_value=(True, result_text)):
            return review_acceptance(
                _SPEC, Path("/tmp/project"), "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path,
                panel_size=panel_size, debug=debug, debug_confirm=debug_confirm,
            )

    def test_setting_off_never_prompts_and_stays_not_met(self):
        with patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input") as mock_input:
            ok, _, verdicts = self._run(debug_confirm=False)
        mock_input.assert_not_called()
        self.assertFalse(ok)
        self.assertIsNone(verdicts[0].verdict)

    def test_stdin_not_a_tty_never_prompts(self):
        with patch("sys.stdin.isatty", return_value=False), \
             patch("builtins.input") as mock_input:
            ok, _, _ = self._run(debug_confirm=True)
        mock_input.assert_not_called()
        self.assertFalse(ok)

    def test_yes_answer_turns_a_missing_verdict_into_a_pass(self):
        with patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input", return_value="y"):
            ok, feedback, _ = self._run()
        self.assertTrue(ok)
        self.assertIsNone(feedback)
        self.assertIn("developer confirmed PASS", self.log_path.read_text())

    def test_no_answer_leaves_the_step_failed(self):
        with patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input", return_value="n"):
            ok, feedback, _ = self._run()
        self.assertFalse(ok)
        self.assertIn("developer confirmed FAIL", feedback)

    def test_unrecognised_input_reprompts_instead_of_passing(self):
        with patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input", side_effect=["banana", "huh", "y"]) as mock_input:
            ok, _, _ = self._run()
        self.assertTrue(ok)
        self.assertEqual(mock_input.call_count, 3)

    def test_end_of_input_counts_as_not_met(self):
        with patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input", side_effect=EOFError):
            ok, _, verdicts = self._run()
        self.assertFalse(ok)
        self.assertIsNone(verdicts[0].verdict)

    def test_interrupt_counts_as_not_met(self):
        with patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input", side_effect=KeyboardInterrupt):
            ok, _, _ = self._run()
        self.assertFalse(ok)

    def test_explicit_pass_is_never_prompted(self):
        with patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input") as mock_input:
            ok, _, _ = self._run(result_text="all good\nVERDICT: PASS")
        mock_input.assert_not_called()
        self.assertTrue(ok)

    def test_explicit_fail_is_never_prompted(self):
        with patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input") as mock_input:
            ok, _, _ = self._run(result_text="missing X\nVERDICT: FAIL")
        mock_input.assert_not_called()
        self.assertFalse(ok)

    def test_prompt_names_the_spec_and_the_reviewer(self):
        captured = {}

        def fake_input(prompt):
            captured["prompt"] = prompt
            return "y"

        with patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input", side_effect=fake_input):
            self._run()
        self.assertIn(_SPEC.id, captured["prompt"])
        self.assertIn("acceptance reviewer", captured["prompt"])

    def test_panel_prompts_never_interleave_and_name_their_lens(self):
        """A missing-verdict panel of 3 must serialise the prompt (never more
        than one input() call in flight) and each prompt names its lens."""
        lock = threading.Lock()
        in_flight = 0
        overlapped = False
        prompts: list[str] = []

        def fake_input(prompt):
            nonlocal in_flight, overlapped
            with lock:
                in_flight += 1
                if in_flight > 1:
                    overlapped = True
            time.sleep(0.05)
            prompts.append(prompt)
            with lock:
                in_flight -= 1
            return "y"

        with patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input", side_effect=fake_input):
            ok, _, verdicts = self._run(panel_size=3)

        self.assertFalse(overlapped)
        self.assertEqual(len(prompts), 3)
        for lens_label in ("correctness", "test quality", "scope"):
            self.assertTrue(any(lens_label in p for p in prompts))
        self.assertTrue(ok)
        self.assertTrue(all(v.passed for v in verdicts))


class InvokeAgentStageTests(unittest.TestCase):
    """Spec S-005: the acceptance reviewer's invoke_agent call is tagged with
    stage="acceptance" for telemetry."""

    def test_passes_stage_acceptance(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "review.log"
            mock_invoke = MagicMock(return_value=(True, "VERDICT: PASS"))
            with patch("harness_core.review.invoke_agent", mock_invoke):
                review_acceptance(_SPEC, Path("/tmp/project"), "claude-opus-4-8",
                                  "claude", ClaudeDriver(), log_path)

            self.assertEqual(mock_invoke.call_args.kwargs["stage"], "acceptance")


if __name__ == "__main__":
    unittest.main()
