"""Unit tests for the gate-aggregation logic in `harness_core.runner`.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from harness_core import runner
from harness_core.config import Settings
from harness_core.state import State
from harness_core.tasks import Task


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


class ReviewGatingByTaskTypeTests(unittest.TestCase):
    """The reviewer runs only when both the global switch and the task's
    resolved review weight (see harness_core.tasks.review_required) allow it.
    """

    def _make_settings(self, review_enabled: bool, state_dir: Path) -> Settings:
        return Settings(
            specs=Path("/tmp/specs"),
            project_dir=Path("/tmp/project"),
            state_dir=state_dir,
            logs_root=state_dir / "logs",
            model="review-model",
            coding_model="coding-model",
            review_enabled=review_enabled,
            review_panel=1,
            max_attempts=1,
            permission_mode="acceptEdits",
            review_permission_mode="plan",
            claude_bin="claude",
            package_manager="auto",
            stack="auto",
            min_coverage=0,
            verify_override=None,
            max_failure_chars=8000,
            agent_timeout=60,
            gate_timeout=60,
        )

    def _run_process_task(self, task_type: str | None, review_enabled: bool):
        with tempfile.TemporaryDirectory() as d:
            state_dir = Path(d)
            task = Task(
                id="T-1", title="Do a thing", verify=["true"], body="",
                path=state_dir / "T-1.md", content_hash="hash", type=task_type,
            )
            settings = self._make_settings(review_enabled, state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_claude", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "is_git_repo", return_value=False), \
                 patch.object(runner, "review_acceptance",
                               return_value=(True, "")) as review_mock:
                status = runner.process_task(task, ["true"], state, settings, reporter)

            self.assertEqual(status, "passed")
            return review_mock

    def test_chore_skips_review_when_globally_enabled(self):
        review_mock = self._run_process_task("chore", review_enabled=True)
        review_mock.assert_not_called()

    def test_feat_fix_debug_run_review_when_globally_enabled(self):
        for task_type in ("feat", "fix", "debug"):
            review_mock = self._run_process_task(task_type, review_enabled=True)
            review_mock.assert_called_once()

    def test_absent_type_runs_review_when_globally_enabled(self):
        review_mock = self._run_process_task(None, review_enabled=True)
        review_mock.assert_called_once()

    def test_global_switch_off_overrides_task_type(self):
        for task_type in ("feat", "fix", "debug", "chore", None):
            review_mock = self._run_process_task(task_type, review_enabled=False)
            review_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
