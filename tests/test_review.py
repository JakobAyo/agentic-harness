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

from harness_core.config import Settings
from harness_core.driver import ClaudeDriver
from harness_core.review import (build_review_prompt, parse_verdict, parse_findings,
                                  review_acceptance)
from harness_core.specs import Spec
from harness_core import telemetry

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

    def test_prompt_instructs_finding_format(self):
        spec = Spec(id="S-000", title="dummy", verify=None, body=_FULL_BODY,
                    path=Path("/tmp/dummy.md"), content_hash="deadbeef")
        prompt = build_review_prompt(spec)

        self.assertIn("FINDING:", prompt)
        self.assertIn("AC-N", prompt)
        self.assertIn("MET", prompt)
        self.assertIn("UNMET", prompt)
        # FINDING: instruction must precede the VERDICT: instruction
        self.assertLess(prompt.index("FINDING:"), prompt.index("VERDICT:"))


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


class ParseFindingsTests(unittest.TestCase):
    def test_well_formed_met(self):
        result = parse_findings("FINDING: AC-1 | MET | file.py:10 | criterion satisfied")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].criterion_id, "AC-1")
        self.assertTrue(result[0].met)
        self.assertEqual(result[0].location, "file.py:10")
        self.assertEqual(result[0].note, "criterion satisfied")

    def test_well_formed_unmet(self):
        result = parse_findings("FINDING: AC-2 | UNMET | file.py:15 | missing check")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].criterion_id, "AC-2")
        self.assertFalse(result[0].met)

    def test_partially_met_counts_as_unmet(self):
        result = parse_findings("FINDING: AC-1 | PARTIALLY MET | src/ | only halfway")
        self.assertEqual(len(result), 1)
        self.assertFalse(result[0].met)

    def test_id_normalisation_no_dash(self):
        result = parse_findings("FINDING: AC3 | MET | f | n")
        self.assertEqual(result[0].criterion_id, "AC-3")

    def test_id_normalisation_space(self):
        result = parse_findings("FINDING: ac 3 | MET | f | n")
        self.assertEqual(result[0].criterion_id, "AC-3")

    def test_id_normalisation_with_dash(self):
        result = parse_findings("FINDING: AC-3 | MET | f | n")
        self.assertEqual(result[0].criterion_id, "AC-3")

    def test_id_normalisation_markdown_bold(self):
        result = parse_findings("FINDING: **AC-3** | MET | f | n")
        self.assertEqual(result[0].criterion_id, "AC-3")

    def test_markdown_bold_line(self):
        result = parse_findings("**FINDING: AC-1 | MET | file.py | ok**")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].criterion_id, "AC-1")
        self.assertTrue(result[0].met)

    def test_markdown_heading_prefix(self):
        result = parse_findings("## FINDING: AC-1 | MET | file.py | ok")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].criterion_id, "AC-1")

    def test_markdown_blockquote_prefix(self):
        result = parse_findings("> FINDING: AC-1 | MET | file.py | ok")
        self.assertEqual(len(result), 1)

    def test_markdown_unordered_list_prefix(self):
        result = parse_findings("- FINDING: AC-1 | MET | file.py | ok")
        self.assertEqual(len(result), 1)

    def test_markdown_ordered_list_prefix(self):
        result = parse_findings("1. FINDING: AC-1 | MET | file.py | ok")
        self.assertEqual(len(result), 1)

    def test_markdown_inline_code(self):
        result = parse_findings("`FINDING: AC-1 | MET | file.py | ok`")
        self.assertEqual(len(result), 1)

    def test_malformed_too_few_fields_skipped(self):
        result = parse_findings("FINDING: AC-1 | MET | only three fields")
        self.assertEqual(result, [])

    def test_malformed_too_many_fields_skipped(self):
        result = parse_findings("FINDING: AC-1 | MET | loc | note | extra")
        self.assertEqual(result, [])

    def test_malformed_no_pipes_skipped(self):
        result = parse_findings("FINDING: garbled no pipes here at all")
        self.assertEqual(result, [])

    def test_unrecognisable_criterion_id_skipped(self):
        result = parse_findings("FINDING: SOMETHING | MET | f | n")
        self.assertEqual(result, [])

    def test_empty_string_returns_empty_list(self):
        self.assertEqual(parse_findings(""), [])

    def test_none_returns_empty_list(self):
        self.assertEqual(parse_findings(None), [])

    def test_no_finding_lines_returns_empty_list(self):
        self.assertEqual(parse_findings("VERDICT: PASS\nsome prose"), [])

    def test_preserves_order(self):
        text = (
            "FINDING: AC-2 | UNMET | src/b.py | missing\n"
            "FINDING: AC-1 | MET | src/a.py | ok\n"
            "FINDING: AC-3 | MET | src/c.py | done\n"
        )
        result = parse_findings(text)
        self.assertEqual([f.criterion_id for f in result], ["AC-2", "AC-1", "AC-3"])

    def test_mixed_valid_and_malformed_only_valid_returned(self):
        text = (
            "FINDING: AC-1 | MET | f | n\n"
            "FINDING: garbled\n"
            "FINDING: AC-2 | UNMET | f | n\n"
        )
        result = parse_findings(text)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0].criterion_id, "AC-1")
        self.assertEqual(result[1].criterion_id, "AC-2")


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
        # All three reviewers dissent, so all three feedback texts must appear.
        ok, feedback, _ = self._run([
            (True, "unique-fail-C\nVERDICT: FAIL"),
            (True, "unique-fail-A\nVERDICT: FAIL"),
            (True, "unique-fail-B\nVERDICT: FAIL"),
        ], panel_size=3)
        self.assertFalse(ok)
        self.assertIn("unique-fail-A", feedback)
        self.assertIn("unique-fail-B", feedback)
        self.assertIn("unique-fail-C", feedback)

    def test_tie_resolves_to_fail(self):
        # 1 of 2 reviewers passes = tie = FAIL.
        ok, _, _ = self._run([
            (True, "missing X\nVERDICT: FAIL"),
            (True, "all good\nVERDICT: PASS"),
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


class FullPanelTests(unittest.TestCase):
    """Every panel reviewer runs on every attempt, including one about to ship.

    Supersedes the S-025 escalation ladder, which ran the rest of the panel
    only after the correctness lens failed — so the only attempts the full
    panel ever read were attempts that were being thrown away.
    """

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.log_path = Path(self._tmpdir.name) / "attempt-1.review.log"

    def _run_counting(self, verdicts, panel_size):
        call_count = 0

        original = _fake_run_capped_for(verdicts)

        def counting_fake(cmd, **kwargs):
            nonlocal call_count
            call_count += 1
            return original(cmd, **kwargs)

        with patch("harness_core.agent.run_capped", side_effect=counting_fake):
            result = review_acceptance(
                _SPEC, Path("/tmp/project"), "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path,
                panel_size=panel_size,
            )
        return result, call_count

    def test_correctness_pass_still_runs_the_rest_of_the_panel(self):
        # The accept path is the expensive one: correctness passing does not
        # commit the attempt without test_quality and scope reading it too.
        (ok, feedback, verdicts), calls = self._run_counting([
            (True, "all good\nVERDICT: PASS"),   # correctness
            (True, "bad tests\nVERDICT: FAIL"),  # test_quality
            (True, "creep\nVERDICT: FAIL"),      # scope
        ], panel_size=3)
        self.assertFalse(ok)
        self.assertIn("bad tests", feedback)
        self.assertIn("creep", feedback)
        self.assertEqual(calls, 3)
        self.assertEqual([v.lens for v in verdicts],
                         ["correctness", "test quality", "scope"])

    def test_unanimous_pass_reports_every_reviewer(self):
        (ok, feedback, verdicts), calls = self._run_counting([
            (True, "ok\nVERDICT: PASS"),
            (True, "ok\nVERDICT: PASS"),
            (True, "ok\nVERDICT: PASS"),
        ], panel_size=3)
        self.assertTrue(ok)
        self.assertIsNone(feedback)
        self.assertEqual(calls, 3)
        self.assertEqual(len(verdicts), 3)
        self.assertTrue(all(v.passed for v in verdicts))

    def test_first_reviewer_fails_panel_overrules(self):
        # Correctness fails, but test_quality and scope both pass → 2/3 = majority PASS.
        (ok, feedback, verdicts), calls = self._run_counting([
            (True, "lone fail\nVERDICT: FAIL"),   # correctness
            (True, "ok\nVERDICT: PASS"),           # test_quality
            (True, "ok\nVERDICT: PASS"),           # scope
        ], panel_size=3)
        self.assertTrue(ok)
        self.assertIsNone(feedback)
        self.assertEqual(len(verdicts), 3)
        self.assertEqual(calls, 3)
        self.assertEqual([v.passed for v in verdicts], [False, True, True])

    def test_first_reviewer_fails_panel_agrees(self):
        # Correctness fails, remaining reviewers also fail → unanimous FAIL.
        (ok, feedback, verdicts), calls = self._run_counting([
            (True, "fail-C\nVERDICT: FAIL"),   # correctness
            (True, "fail-A\nVERDICT: FAIL"),   # test_quality
            (True, "fail-B\nVERDICT: FAIL"),   # scope
        ], panel_size=3)
        self.assertFalse(ok)
        self.assertIn("fail-A", feedback)
        self.assertIn("fail-B", feedback)
        self.assertIn("fail-C", feedback)
        self.assertEqual(calls, 3)

    def test_first_reviewer_errors_rest_of_panel_still_runs(self):
        # A reviewer that errors has ok=False → treated as FAIL in the tally.
        (ok, feedback, verdicts), calls = self._run_counting([
            (False, "boom"),                    # correctness errors → FAIL
            (True, "ok\nVERDICT: PASS"),        # test_quality
            (True, "ok\nVERDICT: PASS"),        # scope
        ], panel_size=3)
        self.assertTrue(ok)  # 2/3 pass → majority PASS
        self.assertEqual(calls, 3)
        self.assertFalse(verdicts[0].passed)

    def test_panel_size_1_unchanged(self):
        # Single-reviewer path is unaffected.
        (ok, feedback, verdicts), calls = self._run_counting(
            [(True, "missing X\nVERDICT: FAIL")], panel_size=1
        )
        self.assertFalse(ok)
        self.assertIn("missing X", feedback)
        self.assertEqual(len(verdicts), 1)
        self.assertIsNone(verdicts[0].lens)
        self.assertEqual(calls, 1)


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
            (True, "fail\nVERDICT: FAIL"),
            (True, "bad\nVERDICT: FAIL"),
            (True, "ok\nVERDICT: PASS"),
        ], panel_size=3)
        self.assertEqual([v.lens for v in verdicts],
                         ["correctness", "test quality", "scope"])
        self.assertEqual([v.passed for v in verdicts], [False, False, True])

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
        # All three carry their parsed verdict (True/False) through.
        _, _, verdicts = self._run([
            (True, "fail\nVERDICT: FAIL"),
            (True, "bad\nVERDICT: FAIL"),
            (True, "ok\nVERDICT: PASS"),
        ], panel_size=3)
        self.assertEqual([v.verdict for v in verdicts], [False, False, True])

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
        """A panel's reviewers run concurrently. A 2-way barrier between reviewers 1
        and 2 would deadlock under sequential execution but completes in parallel."""
        import threading

        barrier = threading.Barrier(2, timeout=5)

        def fake_barrier_run_capped(cmd, **kwargs):
            prompt = ""
            for j, arg in enumerate(cmd):
                if arg == "-p" and j + 1 < len(cmd):
                    prompt = cmd[j + 1]
                    break
            if "correctness" in prompt:
                # Correctness dissents; the panel still overrules it 2-1 here.
                return 0, json.dumps({"result": "VERDICT: FAIL", "is_error": False}), "", False
            # Remaining reviewers must reach the barrier simultaneously.
            barrier.wait()
            return 0, json.dumps({"result": "ok\nVERDICT: PASS", "is_error": False}), "", False

        with patch("harness_core.agent.run_capped", side_effect=fake_barrier_run_capped):
            ok, _, verdicts = review_acceptance(
                _SPEC, Path("/tmp/project"), "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path,
                panel_size=3,
            )
        self.assertTrue(ok)   # 2/3 pass → majority PASS
        self.assertEqual(len(verdicts), 3)

    def test_panel_verdicts_stay_in_panel_order_when_reviewers_finish_out_of_order(self):
        """Scope (r2) finishes before test_quality (r1); verdicts must still be
        returned in panel order [r0, r1, r2]."""
        import threading

        r2_done = threading.Event()

        def fake_ordered_run_capped(cmd, **kwargs):
            prompt = ""
            for j, arg in enumerate(cmd):
                if arg == "-p" and j + 1 < len(cmd):
                    prompt = cmd[j + 1]
                    break
            if "correctness" in prompt:
                # r0 finishes immediately.
                return (0, json.dumps({"result": "r0-fail\nVERDICT: FAIL",
                                       "is_error": False}), "", False)
            elif "test quality" in prompt:
                # r1 waits for r2 to finish first.
                r2_done.wait(timeout=5)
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

        # r2 (scope) finished before r1 (test_quality) — verdicts stay in panel order.
        self.assertEqual([v.lens for v in verdicts], ["correctness", "test quality", "scope"])
        self.assertEqual([v.passed for v in verdicts], [False, False, True])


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
        """Prompts for a panel's no-verdict reviewers must be serialised (never
        more than one input() call in flight) and each must name its lens.

        With two-phase execution: reviewer 0 runs first, gets no-verdict, and
        is prompted.  Its prompt is answered "n" (FAIL) to trigger escalation;
        reviewers 1 and 2 then run concurrently, each gets a no-verdict prompt
        (answered "y"), and those prompts must not interleave.
        """
        lock = threading.Lock()
        in_flight = 0
        overlapped = False
        prompts: list[str] = []
        # First prompt (reviewer 0): answer "n" to force escalation.
        # Next two prompts (reviewers 1 and 2): answer "y" to confirm pass.
        answers = iter(["n", "y", "y"])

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
            return next(answers)

        with patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input", side_effect=fake_input):
            ok, _, verdicts = self._run(panel_size=3)

        self.assertFalse(overlapped)
        self.assertEqual(len(prompts), 3)
        for lens_label in ("correctness", "test quality", "scope"):
            self.assertTrue(any(lens_label in p for p in prompts))
        # reviewer 0 FAIL (developer said "n"), reviewers 1+2 PASS ("y") → 2/3 majority PASS.
        self.assertTrue(ok)
        self.assertEqual([v.passed for v in verdicts], [False, True, True])


class ReviewFeedbackAggregationTests(unittest.TestCase):
    """S-023: criterion-grouped, deduplicated, budget-capped feedback aggregation."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.log_path = Path(self._tmpdir.name) / "attempt-1.review.log"

    def _run(self, verdicts, panel_size, max_chars=8000):
        with patch("harness_core.agent.run_capped",
                   side_effect=_fake_run_capped_for(verdicts)):
            return review_acceptance(
                _SPEC, Path("/tmp/project"), "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path,
                panel_size=panel_size, max_chars=max_chars,
            )

    def test_over_budget_panel_keeps_every_unmet_criterion(self):
        long_note = "x" * 200
        r1 = (
            f"FINDING: AC-1 | UNMET | file.py:1 | {long_note}\n"
            f"FINDING: AC-2 | MET | file.py:2 | ok\n"
            "VERDICT: FAIL"
        )
        r2 = (
            f"FINDING: AC-1 | MET | file.py:1 | ok\n"
            f"FINDING: AC-2 | UNMET | file.py:2 | {long_note}\n"
            "VERDICT: FAIL"
        )
        r3 = (
            f"FINDING: AC-1 | MET | file.py:1 | ok\n"
            f"FINDING: AC-2 | MET | file.py:2 | ok\n"
            f"FINDING: AC-3 | UNMET | file.py:3 | {long_note}\n"
            "VERDICT: FAIL"
        )
        ok, feedback, _ = self._run(
            [(True, r1), (True, r2), (True, r3)],
            panel_size=3, max_chars=500,
        )
        self.assertFalse(ok)
        self.assertIn("AC-1", feedback)
        self.assertIn("AC-2", feedback)
        self.assertIn("AC-3", feedback)

    def test_same_criterion_same_evidence_reported_once(self):
        r1 = "FINDING: AC-1 | UNMET | file.py:10 | missing check\nVERDICT: FAIL"
        r2 = "FINDING: AC-1 | UNMET | file.py:10 | missing check\nVERDICT: FAIL"
        ok, feedback, _ = self._run([(True, r1), (True, r2)], panel_size=2)
        self.assertFalse(ok)
        self.assertEqual(feedback.count("missing check"), 1)

    def test_same_criterion_different_evidence_both_kept(self):
        r1 = "FINDING: AC-1 | UNMET | file.py:10 | missing null check\nVERDICT: FAIL"
        r2 = "FINDING: AC-1 | UNMET | review.py:5 | wrong logic\nVERDICT: FAIL"
        ok, feedback, _ = self._run([(True, r1), (True, r2)], panel_size=2)
        self.assertFalse(ok)
        self.assertIn("missing null check", feedback)
        self.assertIn("wrong logic", feedback)

    def test_panel_with_prose_only_reviewer_includes_prose(self):
        r1 = "FINDING: AC-1 | UNMET | file.py:1 | missing\nVERDICT: FAIL"
        r2 = "No findings, just prose about why it fails.\nVERDICT: FAIL"
        ok, feedback, _ = self._run([(True, r1), (True, r2)], panel_size=2)
        self.assertFalse(ok)
        self.assertIn("AC-1", feedback)
        self.assertIn("just prose about why it fails", feedback)

    def test_max_chars_never_exceeded(self):
        long_note = "y" * 1000
        r1 = f"FINDING: AC-1 | UNMET | file.py:1 | {long_note}\nVERDICT: FAIL"
        r2 = f"FINDING: AC-2 | UNMET | file.py:2 | {long_note}\nVERDICT: FAIL"
        r3 = f"FINDING: AC-3 | UNMET | file.py:3 | {long_note}\nVERDICT: FAIL"
        _, feedback, _ = self._run(
            [(True, r1), (True, r2), (True, r3)],
            panel_size=3, max_chars=300,
        )
        self.assertLessEqual(len(feedback), 300)

    def test_single_reviewer_no_findings_preserves_tail_slice(self):
        long_text = "a" * 100 + "\nVERDICT: FAIL"
        ok, feedback, _ = self._run([(True, long_text)], panel_size=1, max_chars=20)
        self.assertFalse(ok)
        self.assertLessEqual(len(feedback), 20)
        self.assertTrue(long_text.endswith(feedback))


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


def _telemetry_settings(project_dir: Path, telemetry_dir: Path) -> Settings:
    return Settings(
        specs=Path("/tmp/specs"),
        project_dir=project_dir,
        state_dir=project_dir / ".harness",
        logs_root=project_dir / ".harness" / "logs",
        model="review-model",
        coding_model="coding-model",
        review_enabled=True,
        review_panel=1,
        structure_gate_enabled=False,
        max_attempts=1,
        driver=ClaudeDriver(),
        claude_bin="claude",
        package_manager="auto",
        stack="auto",
        min_coverage=0,
        verify_override=None,
        max_failure_chars=8000,
        agent_timeout=60,
        gate_timeout=60,
        debug=False,
        terminal="x-terminal-emulator",
        debug_confirm=False,
        telemetry_dir=telemetry_dir,
    )


class VerdictTelemetryTests(unittest.TestCase):
    """Spec S-007: `review_acceptance` emits one `verdict` event per panel
    member, distinguishing an explicit FAIL from no usable verdict, and
    still emitting a full panel of events when a reviewer raises."""

    def setUp(self):
        telemetry.reset_for_tests()
        self.addCleanup(telemetry.reset_for_tests)
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.project_dir = Path(self._tmpdir.name) / "project"
        self.project_dir.mkdir()
        self.telemetry_dir = Path(self._tmpdir.name) / "telemetry"
        self.log_path = self.project_dir / "attempt-1.review.log"

    def _events(self) -> list[dict]:
        run_id = telemetry.current_run_id()
        slug = telemetry.project_slug(self.project_dir)
        path = self.telemetry_dir / slug / "_runs" / run_id / "events.jsonl"
        if not path.is_file():
            return []
        events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        return [e for e in events if e["event_type"] == "verdict"]

    def _begin_run(self) -> None:
        telemetry.begin_run(_telemetry_settings(self.project_dir, self.telemetry_dir))

    def test_panel_of_three_emits_three_events_in_panel_order(self):
        # First reviewer (correctness) fails to trigger escalation so all three run.
        self._begin_run()
        with patch("harness_core.agent.run_capped",
                   side_effect=_fake_run_capped_for([
                       (True, "ok\nVERDICT: FAIL"),
                       (True, "bad\nVERDICT: FAIL"),
                       (True, "ok\nVERDICT: PASS"),
                   ])):
            review_acceptance(
                _SPEC, self.project_dir, "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path, panel_size=3,
            )

        events = sorted(self._events(), key=lambda e: e["panel_index"])
        self.assertEqual(len(events), 3)
        self.assertEqual([e["panel_index"] for e in events], [1, 2, 3])
        self.assertEqual([e["panel_size"] for e in events], [3, 3, 3])
        self.assertEqual([e["lens"] for e in events],
                         ["correctness", "test quality", "scope"])
        self.assertTrue(all(e["reviewer_kind"] == "acceptance" for e in events))
        self.assertEqual([e["passed"] for e in events], [False, False, True])
        self.assertEqual([e["raw_verdict"] for e in events], [False, False, True])
        self.assertTrue(all(e["agent_ok"] for e in events))
        self.assertTrue(all(e["debug_confirmed"] is False for e in events))
        self.assertGreater(events[0]["feedback_chars"], 0)  # FAIL -> feedback text
        self.assertEqual(events[2]["feedback_chars"], 0)    # PASS -> no feedback
        self.assertEqual(
            [Path(e["log_path"]).name for e in events],
            ["attempt-1.review.r1.log", "attempt-1.review.r2.log", "attempt-1.review.r3.log"],
        )

    def test_raw_verdict_null_is_distinct_from_explicit_fail(self):
        self._begin_run()
        with patch("harness_core.agent.run_capped",
                   side_effect=_fake_run_capped_for([
                       (True, "bad\nVERDICT: FAIL"),
                       (True, "rambling notes, no verdict line"),
                   ])):
            review_acceptance(
                _SPEC, self.project_dir, "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path, panel_size=2,
            )

        events = {e["lens"]: e for e in self._events()}
        self.assertFalse(events["correctness"]["passed"])
        self.assertEqual(events["correctness"]["raw_verdict"], False)
        self.assertFalse(events["test quality"]["passed"])
        self.assertIsNone(events["test quality"]["raw_verdict"])

    def test_exception_in_one_reviewer_still_yields_panel_size_events(self):
        # Exception in correctness (reviewer 0) triggers escalation; test_quality
        # and scope run and both pass.  All three events must still be emitted.
        self._begin_run()

        def fake_invoke(prompt, *args, **kwargs):
            if "correctness" in prompt:
                raise RuntimeError("boom")
            return True, "ok\nVERDICT: PASS"

        with patch("harness_core.review.invoke_agent", side_effect=fake_invoke):
            review_acceptance(
                _SPEC, self.project_dir, "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path, panel_size=3,
            )

        events = sorted(self._events(), key=lambda e: e["panel_index"])
        self.assertEqual(len(events), 3)
        failed = next(e for e in events if e["lens"] == "correctness")
        self.assertFalse(failed["passed"])
        self.assertIsNone(failed["raw_verdict"])
        self.assertFalse(failed["agent_ok"])
        self.assertFalse(failed["debug_confirmed"])
        self.assertGreater(failed["feedback_chars"], 0)

        others = [e for e in events if e["lens"] != "correctness"]
        self.assertTrue(all(e["passed"] for e in others))
        self.assertTrue(all(e["agent_ok"] for e in others))

    def test_debug_confirmed_true_when_developer_answers_the_prompt(self):
        self._begin_run()
        with patch("harness_core.review.invoke_agent",
                   return_value=(True, "rambling, forgot to vote")), \
             patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input", return_value="y"):
            review_acceptance(
                _SPEC, self.project_dir, "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path,
                panel_size=1, debug=True, debug_confirm=True,
            )

        events = self._events()
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0]["debug_confirmed"])
        self.assertTrue(events[0]["passed"])
        self.assertIsNone(events[0]["raw_verdict"])

    def test_verdict_event_carries_unmet_ids_and_finding_count_when_findings_present(self):
        self._begin_run()
        reviewer_output = (
            "FINDING: AC-1 | UNMET | file.py:1 | missing check\n"
            "FINDING: AC-2 | MET | file.py:2 | ok\n"
            "FINDING: AC-3 | UNMET | file.py:3 | wrong logic\n"
            "VERDICT: FAIL"
        )
        with patch("harness_core.review.invoke_agent",
                   return_value=(True, reviewer_output)):
            review_acceptance(
                _SPEC, self.project_dir, "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path, panel_size=1,
            )

        events = self._events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["finding_count"], 3)
        self.assertEqual(events[0]["unmet_criterion_ids"], ["AC-1", "AC-3"])

    def test_verdict_event_carries_empty_list_and_zero_when_no_findings(self):
        self._begin_run()
        with patch("harness_core.review.invoke_agent",
                   return_value=(True, "prose only, no finding lines\nVERDICT: FAIL")):
            review_acceptance(
                _SPEC, self.project_dir, "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path, panel_size=1,
            )

        events = self._events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["unmet_criterion_ids"], [])
        self.assertEqual(events[0]["finding_count"], 0)

    def test_verdict_event_carries_empty_list_and_zero_when_agent_errored(self):
        self._begin_run()

        def fake_invoke(prompt, *args, **kwargs):
            raise RuntimeError("agent boom")

        with patch("harness_core.review.invoke_agent", side_effect=fake_invoke):
            ok, _, _ = review_acceptance(
                _SPEC, self.project_dir, "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path, panel_size=1,
            )

        self.assertFalse(ok)
        events = self._events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["unmet_criterion_ids"], [])
        self.assertEqual(events[0]["finding_count"], 0)

    def test_telemetry_failure_does_not_change_verdict(self):
        self._begin_run()
        reviewer_output = (
            "FINDING: AC-1 | UNMET | file.py:1 | missing\n"
            "VERDICT: FAIL"
        )
        original_emit = telemetry.emit

        def failing_emit(event_type, **kwargs):
            if event_type == "verdict":
                raise OSError("disk full")
            original_emit(event_type, **kwargs)

        with patch("harness_core.review.invoke_agent",
                   return_value=(True, reviewer_output)), \
             patch("harness_core.telemetry.emit", side_effect=failing_emit):
            ok, feedback, verdicts = review_acceptance(
                _SPEC, self.project_dir, "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path, panel_size=1,
            )

        self.assertFalse(ok)
        self.assertIn("missing", feedback)
        self.assertEqual(len(verdicts), 1)
        self.assertFalse(verdicts[0].passed)


if __name__ == "__main__":
    unittest.main()
