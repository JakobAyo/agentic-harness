"""Unit tests for `harness_core.review` -- the acceptance-criteria reviewer.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness_core.config import DEFAULT_PERMISSION_MODE, DEFAULT_REVIEW_PERMISSION_MODE
from harness_core.review import build_review_prompt, review_acceptance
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
    """Build a run_capped side_effect that returns `verdicts` in call order.

    Each entry is (ok, result_text); `ok` drives the JSON `is_error` flag so
    `invoke_claude` reports it regardless of the fake exit code.
    """
    responses = iter(verdicts)

    def fake_run_capped(cmd, **kwargs):
        ok, text = next(responses)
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


class ReviewPermissionModeTests(unittest.TestCase):
    def test_reviewer_command_uses_read_only_mode_not_accept_edits(self):
        spec = Spec(id="S-000", title="dummy", verify=None, body="body",
                    path=Path("/tmp/dummy.md"), content_hash="deadbeef")
        fake_response = json.dumps({"result": "looks good\nVERDICT: PASS"})
        recorded_cmds: list[list[str]] = []

        def fake_run_capped(cmd, **kwargs):
            recorded_cmds.append(cmd)
            return 0, fake_response, "", False

        with patch("harness_core.claude.run_capped", side_effect=fake_run_capped):
            review_acceptance(
                spec, Path("/tmp/project"), "claude-opus-4-8",
                DEFAULT_REVIEW_PERMISSION_MODE, "claude", Path("/tmp/log.txt"),
            )

        self.assertEqual(len(recorded_cmds), 1)
        cmd = recorded_cmds[0]
        self.assertIn("--permission-mode", cmd)
        mode_idx = cmd.index("--permission-mode") + 1
        self.assertEqual(cmd[mode_idx], DEFAULT_REVIEW_PERMISSION_MODE)
        self.assertNotIn(DEFAULT_PERMISSION_MODE, cmd)


class ReviewPanelMajorityTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.log_path = Path(self._tmpdir.name) / "attempt-1.review.log"

    def _run(self, verdicts, panel_size):
        with patch("harness_core.claude.run_capped",
                   side_effect=_fake_run_capped_for(verdicts)):
            return review_acceptance(
                _SPEC, Path("/tmp/project"), "claude-opus-4-8",
                DEFAULT_REVIEW_PERMISSION_MODE, "claude", self.log_path,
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
        with patch("harness_core.claude.run_capped",
                   side_effect=_fake_run_capped_for(verdicts)):
            return review_acceptance(
                _SPEC, Path("/tmp/project"), "claude-opus-4-8",
                DEFAULT_REVIEW_PERMISSION_MODE, "claude", self.log_path,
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


if __name__ == "__main__":
    unittest.main()
