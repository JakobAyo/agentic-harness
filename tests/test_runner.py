"""Unit tests for the gate-aggregation logic in `harness_core.runner`.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from harness_core import runner


class _RecordingReporter:
    """Stand-in for Reporter capturing per-gate verify_result calls."""

    def __init__(self):
        self.verify_calls: list[tuple[str, bool, int]] = []

    def verify_result(self, cmd, ok, code, elapsed, log_path) -> None:
        self.verify_calls.append((cmd, ok, code))


class RunGatesTests(unittest.TestCase):
    def test_runs_every_gate_and_aggregates_all_failures(self):
        cmds = ["lint", "test", "build"]
        fake_results = {
            "lint": (1, "lint output boom"),
            "test": (0, "tests ok"),
            "build": (2, "build output kaboom"),
        }

        def fake_run_command(cmd, cwd, log_path, timeout):
            return fake_results[cmd]

        reporter = _RecordingReporter()
        with patch.object(runner, "run_command", side_effect=fake_run_command):
            ok, report, failed = runner._run_gates(
                cmds, Path("/tmp/project"), Path("/tmp/logs"), 1, 60, reporter)

        self.assertFalse(ok)
        self.assertEqual(failed, ["lint", "build"])
        # No early break: every gate ran despite the first one failing.
        self.assertEqual([c for c, _, _ in reporter.verify_calls], cmds)
        # The aggregated report references every failing command and its output.
        self.assertIn("$ lint", report)
        self.assertIn("lint output boom", report)
        self.assertIn("$ build", report)
        self.assertIn("build output kaboom", report)
        self.assertNotIn("tests ok", report)

    def test_all_gates_passing_yields_no_failure_report(self):
        cmds = ["lint", "test"]

        def fake_run_command(cmd, cwd, log_path, timeout):
            return (0, "all good")

        reporter = _RecordingReporter()
        with patch.object(runner, "run_command", side_effect=fake_run_command):
            ok, report, failed = runner._run_gates(
                cmds, Path("/tmp/project"), Path("/tmp/logs"), 1, 60, reporter)

        self.assertTrue(ok)
        self.assertIsNone(report)
        self.assertEqual(failed, [])


if __name__ == "__main__":
    unittest.main()
