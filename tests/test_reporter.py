"""Unit tests for `harness_core.reporter` -- rendering of review/structure
outcomes, in particular the three-state PASS / FAIL / no-verdict-emitted
distinction (see spec S-011).

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import io
import unittest
from pathlib import Path

from harness_core.reporter import Reporter
from harness_core.review import ReviewerVerdict


def _reporter() -> tuple[Reporter, io.StringIO]:
    """A Reporter writing plain ASCII (no ANSI codes) to a capturable stream."""
    stream = io.StringIO()
    return Reporter(stream=stream, color=False), stream


class StructureResultTests(unittest.TestCase):
    def test_followed_renders_as_passed(self):
        reporter, stream = _reporter()
        reporter.structure_result(True, 1.0, Path("/tmp/s.log"), True)
        out = stream.getvalue()
        self.assertIn("file structure followed", out)
        self.assertNotIn("NOT followed", out)
        self.assertNotIn("no verdict", out)

    def test_genuine_fail_renders_not_followed(self):
        reporter, stream = _reporter()
        reporter.structure_result(False, 1.0, Path("/tmp/s.log"), False)
        out = stream.getvalue()
        self.assertIn("file structure NOT followed", out)
        self.assertNotIn("no verdict", out)
        self.assertIn("/tmp/s.log", out)

    def test_no_verdict_renders_distinctly_from_not_followed(self):
        reporter, stream = _reporter()
        reporter.structure_result(False, 1.0, Path("/tmp/s.log"), None)
        out = stream.getvalue()
        self.assertIn("structure reviewer emitted no verdict", out)
        self.assertNotIn("NOT followed", out)
        # Still actionable -- points at the reviewer's own log.
        self.assertIn("/tmp/s.log", out)

    def test_omitted_verdict_defaults_to_the_old_not_followed_rendering(self):
        # Backward-compatible default for any caller that hasn't been updated
        # to pass the new three-state verdict.
        reporter, stream = _reporter()
        reporter.structure_result(False, 1.0, Path("/tmp/s.log"))
        self.assertIn("file structure NOT followed", stream.getvalue())


class ReviewResultLoneReviewerTests(unittest.TestCase):
    def test_pass_renders_as_met(self):
        reporter, stream = _reporter()
        verdicts = [ReviewerVerdict(lens=None, passed=True,
                                    log_path=Path("/tmp/r.log"), verdict=True)]
        reporter.review_result(True, 1.0, Path("/tmp/r.log"), verdicts)
        out = stream.getvalue()
        self.assertIn("acceptance criteria met", out)

    def test_genuine_fail_renders_not_met(self):
        reporter, stream = _reporter()
        verdicts = [ReviewerVerdict(lens=None, passed=False,
                                    log_path=Path("/tmp/r.log"), verdict=False)]
        reporter.review_result(False, 1.0, Path("/tmp/r.log"), verdicts)
        out = stream.getvalue()
        self.assertIn("acceptance criteria NOT met", out)
        self.assertNotIn("no verdict", out)
        self.assertIn("/tmp/r.log", out)

    def test_no_verdict_renders_distinctly(self):
        reporter, stream = _reporter()
        verdicts = [ReviewerVerdict(lens=None, passed=False,
                                    log_path=Path("/tmp/r.log"), verdict=None)]
        reporter.review_result(False, 1.0, Path("/tmp/r.log"), verdicts)
        out = stream.getvalue()
        self.assertIn("acceptance reviewer emitted no verdict", out)
        self.assertNotIn("acceptance criteria NOT met", out)
        self.assertIn("/tmp/r.log", out)


class ReviewPanelTests(unittest.TestCase):
    def test_lone_reviewer_panel_is_a_noop(self):
        reporter, stream = _reporter()
        verdicts = [ReviewerVerdict(lens=None, passed=True,
                                    log_path=Path("/tmp/r.log"), verdict=True)]
        reporter.review_panel(verdicts)
        self.assertEqual(stream.getvalue(), "")

    def test_panel_marks_pass_fail_and_no_verdict_lenses_distinctly(self):
        reporter, stream = _reporter()
        verdicts = [
            ReviewerVerdict(lens="correctness", passed=True,
                            log_path=Path("/tmp/r1.log"), verdict=True),
            ReviewerVerdict(lens="test quality", passed=False,
                            log_path=Path("/tmp/r2.log"), verdict=False),
            ReviewerVerdict(lens="scope", passed=False,
                            log_path=Path("/tmp/r3.log"), verdict=None),
        ]
        reporter.review_panel(verdicts)
        out = stream.getvalue()
        lines = out.splitlines()

        pass_line = next(line for line in lines if "correctness" in line)
        self.assertNotIn("no verdict", pass_line)

        fail_line = next(line for line in lines if "test quality" in line)
        self.assertTrue(fail_line.strip().startswith("X"))
        self.assertNotIn("no verdict", fail_line)
        self.assertIn("/tmp/r2.log", fail_line)

        no_verdict_line = next(line for line in lines if "scope" in line)
        self.assertIn("no verdict emitted", no_verdict_line)
        self.assertIn("/tmp/r3.log", no_verdict_line)


class ReviewResultPanelSummaryTests(unittest.TestCase):
    """The aggregate panel line (review_result) keeps its existing pass-count
    summary; the per-lens breakdown (review_panel) is what carries the
    no-verdict distinction for a panel."""

    def test_panel_fail_summary_is_unchanged(self):
        reporter, stream = _reporter()
        verdicts = [
            ReviewerVerdict(lens="correctness", passed=True,
                            log_path=Path("/tmp/r1.log"), verdict=True),
            ReviewerVerdict(lens="test quality", passed=False,
                            log_path=Path("/tmp/r2.log"), verdict=None),
            ReviewerVerdict(lens="scope", passed=False,
                            log_path=Path("/tmp/r3.log"), verdict=False),
        ]
        reporter.review_result(False, 1.0, Path("/tmp/r.log"), verdicts)
        out = stream.getvalue()
        self.assertIn("acceptance criteria NOT met", out)
        self.assertIn("1/3 passed", out)


if __name__ == "__main__":
    unittest.main()
