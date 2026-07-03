"""Unit tests for the gate-aggregation logic in `harness_core.runner`.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from harness_core import runner
from harness_core.config import Settings
from harness_core.git import current_branch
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


def _run_git(project_dir: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=str(project_dir), capture_output=True, text=True,
    )


def _init_repo(project_dir: Path) -> str:
    """Init a throwaway repo with one commit; returns the initial branch name."""
    _run_git(project_dir, "init", "-q")
    _run_git(project_dir, "config", "user.email", "test@example.com")
    _run_git(project_dir, "config", "user.name", "Test")
    (project_dir / "README.md").write_text("hello\n", encoding="utf-8")
    _run_git(project_dir, "add", "README.md")
    _run_git(project_dir, "commit", "-q", "-m", "initial commit")
    return current_branch(project_dir)


class FeatureBranchGroupingTests(unittest.TestCase):
    """`run_tasks` groups consecutive same-`branch` tasks onto one feature
    branch, always forked from the run's starting branch -- exercised
    against a real temporary git repo (see task T-003).
    """

    def _make_settings(self, project_dir: Path, state_dir: Path) -> Settings:
        return Settings(
            specs=Path("/tmp/specs"),
            project_dir=project_dir,
            state_dir=state_dir,
            logs_root=state_dir / "logs",
            model="review-model",
            coding_model="coding-model",
            review_enabled=False,
            review_panel=1,
            max_attempts=1,
            permission_mode="acceptEdits",
            review_permission_mode="plan",
            claude_bin="claude",
            package_manager="auto",
            stack="auto",
            min_coverage=0,
            verify_override=["true"],
            max_failure_chars=8000,
            agent_timeout=60,
            gate_timeout=60,
        )

    def _fake_invoke_claude(self, prompt, project_dir, model, permission_mode,
                            claude_bin, log_path, timeout, log_composition=False):
        task_id = re.search(r"## Task: (\S+)", prompt).group(1)
        (project_dir / f"{task_id}.txt").write_text(task_id, encoding="utf-8")
        return True, ""

    def _fake_git_commit(self, project_dir, message, spec_id, claude_bin="claude",
                         log_path=None, timeout=60):
        _run_git(project_dir, "add", "-A")
        _run_git(project_dir, "commit", "-q", "-m", message)
        return _run_git(project_dir, "rev-parse", "HEAD").stdout.strip()

    def test_two_feature_groups_branch_from_base_not_from_each_other(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            base_branch = _init_repo(project_dir)

            tasks = [
                Task(id="T-1", title="A1", verify=None, body="",
                     path=project_dir / "T-1.md", content_hash="h1",
                     branch="feature/a"),
                Task(id="T-2", title="A2", verify=None, body="",
                     path=project_dir / "T-2.md", content_hash="h2",
                     branch="feature/a"),
                Task(id="T-3", title="B1", verify=None, body="",
                     path=project_dir / "T-3.md", content_hash="h3",
                     branch="feature/b"),
                Task(id="T-4", title="B2", verify=None, body="",
                     path=project_dir / "T-4.md", content_hash="h4",
                     branch="feature/b"),
            ]

            settings = self._make_settings(project_dir, state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_claude", side_effect=self._fake_invoke_claude), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", side_effect=self._fake_git_commit):
                exit_code = runner.run_tasks(tasks, state, settings, reporter)

            self.assertEqual(exit_code, 0)
            # Ends on the second feature's branch.
            self.assertEqual(current_branch(project_dir), "feature/b")

            # feature/a has group A's commits but not group B's.
            _run_git(project_dir, "checkout", "-q", "feature/a")
            self.assertTrue((project_dir / "T-1.txt").exists())
            self.assertTrue((project_dir / "T-2.txt").exists())
            self.assertFalse((project_dir / "T-3.txt").exists())
            self.assertFalse((project_dir / "T-4.txt").exists())

            # feature/b was forked from the base branch, not from feature/a:
            # it has group B's commits but none of group A's.
            _run_git(project_dir, "checkout", "-q", "feature/b")
            self.assertTrue((project_dir / "T-3.txt").exists())
            self.assertTrue((project_dir / "T-4.txt").exists())
            self.assertFalse((project_dir / "T-1.txt").exists())
            self.assertFalse((project_dir / "T-2.txt").exists())

            # The base branch itself never picked up any task's changes.
            _run_git(project_dir, "checkout", "-q", base_branch)
            self.assertFalse((project_dir / "T-1.txt").exists())
            self.assertFalse((project_dir / "T-3.txt").exists())

    def test_branchless_run_never_switches_branches(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            base_branch = _init_repo(project_dir)

            tasks = [
                Task(id="T-1", title="A1", verify=None, body="",
                     path=project_dir / "T-1.md", content_hash="h1"),
                Task(id="T-2", title="A2", verify=None, body="",
                     path=project_dir / "T-2.md", content_hash="h2"),
            ]

            settings = self._make_settings(project_dir, state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_claude", side_effect=self._fake_invoke_claude), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", side_effect=self._fake_git_commit), \
                 patch.object(runner, "switch_branch") as switch_mock:
                exit_code = runner.run_tasks(tasks, state, settings, reporter)

            self.assertEqual(exit_code, 0)
            switch_mock.assert_not_called()
            self.assertEqual(current_branch(project_dir), base_branch)
            self.assertTrue((project_dir / "T-1.txt").exists())
            self.assertTrue((project_dir / "T-2.txt").exists())

    def test_halt_on_mid_group_failure_stops_further_branch_switches(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            _init_repo(project_dir)

            tasks = [
                Task(id="T-1", title="A1", verify=["check-T-1"], body="",
                     path=project_dir / "T-1.md", content_hash="h1",
                     branch="feature/a"),
                Task(id="T-2", title="A2", verify=["check-T-2"], body="",
                     path=project_dir / "T-2.md", content_hash="h2",
                     branch="feature/a"),
                Task(id="T-3", title="A3", verify=["check-T-3"], body="",
                     path=project_dir / "T-3.md", content_hash="h3",
                     branch="feature/a"),
                Task(id="T-4", title="B1", verify=["check-T-4"], body="",
                     path=project_dir / "T-4.md", content_hash="h4",
                     branch="feature/b"),
                Task(id="T-5", title="B2", verify=["check-T-5"], body="",
                     path=project_dir / "T-5.md", content_hash="h5",
                     branch="feature/b"),
            ]

            def fake_run_command(cmd, cwd, log_path, timeout):
                return (1, "boom") if cmd == "check-T-2" else (0, "ok")

            settings = self._make_settings(project_dir, state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_claude", side_effect=self._fake_invoke_claude), \
                 patch.object(runner, "run_command", side_effect=fake_run_command), \
                 patch.object(runner, "git_commit", side_effect=self._fake_git_commit), \
                 patch.object(runner, "switch_branch") as switch_mock:
                exit_code = runner.run_tasks(tasks, state, settings, reporter)

            self.assertEqual(exit_code, 1)

            # T-1, before the mid-group failure, ran; nothing scheduled after
            # T-2 (the halted task) did -- neither the rest of its own group
            # nor the next feature group.
            self.assertTrue((project_dir / "T-1.txt").exists())
            self.assertFalse((project_dir / "T-3.txt").exists())
            self.assertFalse((project_dir / "T-4.txt").exists())
            self.assertFalse((project_dir / "T-5.txt").exists())

            # Only entering feature/a switched branches (base, then
            # feature/a); feature/b, the next group scheduled after the
            # halted task, was never named in a switch_branch call.
            switched_branches = [call.args[1] for call in switch_mock.call_args_list]
            self.assertEqual(switched_branches.count("feature/a"), 1)
            self.assertNotIn("feature/b", switched_branches)
            self.assertEqual(switch_mock.call_count, 2)


class FeatureCompletionDocsTests(unittest.TestCase):
    """Once every task in a feature group passes, the harness updates
    CHANGELOG.md and makes one best-effort README.md attempt, committing the
    result before the next group starts (see task T-004).
    """

    def _make_settings(self, project_dir: Path, state_dir: Path) -> Settings:
        return Settings(
            specs=Path("/tmp/specs"),
            project_dir=project_dir,
            state_dir=state_dir,
            logs_root=state_dir / "logs",
            model="review-model",
            coding_model="coding-model",
            review_enabled=False,
            review_panel=1,
            max_attempts=1,
            permission_mode="acceptEdits",
            review_permission_mode="plan",
            claude_bin="claude",
            package_manager="auto",
            stack="auto",
            min_coverage=0,
            verify_override=["true"],
            max_failure_chars=8000,
            agent_timeout=60,
            gate_timeout=60,
        )

    def _fake_invoke_claude(self, prompt, project_dir, model, permission_mode,
                            claude_bin, log_path, timeout, log_composition=False):
        match = re.search(r"## Task: (\S+)", prompt)
        if match:
            (project_dir / f"{match.group(1)}.txt").write_text(match.group(1), encoding="utf-8")
        return True, ""

    def _fake_git_commit(self, project_dir, message, spec_id, claude_bin="claude",
                         log_path=None, timeout=60):
        _run_git(project_dir, "add", "-A")
        r = _run_git(project_dir, "commit", "-q", "-m", message)
        if r.returncode != 0:
            return None
        return _run_git(project_dir, "rev-parse", "HEAD").stdout.strip()

    def test_feature_group_triggers_one_changelog_update_and_one_readme_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            _init_repo(project_dir)
            (project_dir / "CHANGELOG.md").write_text(
                "# Changelog\n\n## [0.1.0] - 2026-01-01\n\n### Added\n- Initial.\n",
                encoding="utf-8",
            )
            _run_git(project_dir, "add", "CHANGELOG.md")
            _run_git(project_dir, "commit", "-q", "-m", "add changelog")

            tasks = [
                Task(id="T-1", title="A1", verify=None, body="",
                     path=project_dir / "T-1.md", content_hash="h1",
                     branch="feature/a"),
                Task(id="T-2", title="A2", verify=None, body="",
                     path=project_dir / "T-2.md", content_hash="h2",
                     branch="feature/a"),
            ]

            settings = self._make_settings(project_dir, state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_claude", side_effect=self._fake_invoke_claude), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", side_effect=self._fake_git_commit), \
                 patch.object(runner, "update_changelog") as changelog_mock, \
                 patch.object(runner, "update_readme_best_effort") as readme_mock:
                exit_code = runner.run_tasks(tasks, state, settings, reporter)

            self.assertEqual(exit_code, 0)
            changelog_mock.assert_called_once()
            self.assertEqual(changelog_mock.call_args[0][1], tasks)
            readme_mock.assert_called_once()
            self.assertEqual(readme_mock.call_args[0][1], tasks)

    def test_branchless_run_never_touches_readme_or_changelog(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            _init_repo(project_dir)

            tasks = [
                Task(id="T-1", title="A1", verify=None, body="",
                     path=project_dir / "T-1.md", content_hash="h1"),
                Task(id="T-2", title="A2", verify=None, body="",
                     path=project_dir / "T-2.md", content_hash="h2"),
            ]

            settings = self._make_settings(project_dir, state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_claude", side_effect=self._fake_invoke_claude), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", side_effect=self._fake_git_commit), \
                 patch.object(runner, "update_changelog") as changelog_mock, \
                 patch.object(runner, "update_readme_best_effort") as readme_mock:
                exit_code = runner.run_tasks(tasks, state, settings, reporter)

            self.assertEqual(exit_code, 0)
            changelog_mock.assert_not_called()
            readme_mock.assert_not_called()
            self.assertFalse((project_dir / "CHANGELOG.md").exists())


class FeaturePushAndPRTests(unittest.TestCase):
    """Once a feature group's docs are committed, `_finish_feature_group`
    pushes the branch and opens a PR against the base branch, never merging
    it, and falls back to a warning + manual commands if push or PR creation
    fails (see task T-005).
    """

    def _make_settings(self, project_dir: Path, state_dir: Path) -> Settings:
        return Settings(
            specs=Path("/tmp/specs"),
            project_dir=project_dir,
            state_dir=state_dir,
            logs_root=state_dir / "logs",
            model="review-model",
            coding_model="coding-model",
            review_enabled=False,
            review_panel=1,
            max_attempts=1,
            permission_mode="acceptEdits",
            review_permission_mode="plan",
            claude_bin="claude",
            package_manager="auto",
            stack="auto",
            min_coverage=0,
            verify_override=["true"],
            max_failure_chars=8000,
            agent_timeout=60,
            gate_timeout=60,
        )

    def _feature_branch_with_commits(self, project_dir: Path) -> str:
        base_branch = _init_repo(project_dir)
        _run_git(project_dir, "checkout", "-q", "-b", "feature/x")
        (project_dir / "a.txt").write_text("a", encoding="utf-8")
        _run_git(project_dir, "add", "a.txt")
        _run_git(project_dir, "commit", "-q", "-m", "T-1 Add A\n\nSpec: T-1")
        (project_dir / "b.txt").write_text("b", encoding="utf-8")
        _run_git(project_dir, "add", "b.txt")
        _run_git(project_dir, "commit", "-q", "-m", "T-2 Add B\n\nSpec: T-2")
        return base_branch

    def _tasks(self, project_dir: Path) -> list[Task]:
        return [
            Task(id="T-1", title="Add A", verify=None, body="",
                 path=project_dir / "T-1.md", content_hash="h1", branch="feature/x"),
            Task(id="T-2", title="Add B", verify=None, body="",
                 path=project_dir / "T-2.md", content_hash="h2", branch="feature/x"),
        ]

    def test_successful_push_opens_pr_with_commit_derived_title_and_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            base_branch = self._feature_branch_with_commits(project_dir)
            tasks = self._tasks(project_dir)
            settings = self._make_settings(project_dir, state_dir)
            reporter = MagicMock()
            captured = {}

            def fake_open_pr(project_dir, base, branch, title, body, gh_bin="gh"):
                captured.update(base=base, branch=branch, title=title, body=body)
                return True, "https://example.com/pr/1"

            with patch.object(runner, "update_changelog"), \
                 patch.object(runner, "update_readme_best_effort"), \
                 patch.object(runner, "git_commit", return_value=None), \
                 patch.object(runner, "push_branch", return_value=True) as push_mock, \
                 patch.object(runner, "open_pull_request", side_effect=fake_open_pr):
                runner._finish_feature_group(base_branch, "feature/x", tasks, settings, reporter)

            push_mock.assert_called_once_with(project_dir, "feature/x")
            self.assertEqual(captured["base"], base_branch)
            self.assertEqual(captured["branch"], "feature/x")
            self.assertIn("Add A", captured["title"])
            self.assertIn("Add A", captured["body"])
            self.assertIn("Add B", captured["body"])
            self.assertIn("T-1", captured["body"])
            self.assertIn("T-2", captured["body"])
            reporter.pr_opened.assert_called_once_with(
                "feature/x", "https://example.com/pr/1")
            reporter.warn.assert_not_called()

    def test_pr_creation_failure_warns_with_manual_commands_and_continues(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            base_branch = self._feature_branch_with_commits(project_dir)
            tasks = self._tasks(project_dir)
            settings = self._make_settings(project_dir, state_dir)
            reporter = MagicMock()

            with patch.object(runner, "update_changelog"), \
                 patch.object(runner, "update_readme_best_effort"), \
                 patch.object(runner, "git_commit", return_value=None), \
                 patch.object(runner, "push_branch", return_value=True), \
                 patch.object(runner, "open_pull_request",
                               return_value=(False, "not authenticated")):
                # Must not raise -- a PR failure is reported, not fatal.
                runner._finish_feature_group(base_branch, "feature/x", tasks, settings, reporter)

            reporter.pr_opened.assert_not_called()
            reporter.warn.assert_called_once()
            warning = reporter.warn.call_args[0][0]
            self.assertIn("gh pr create", warning)
            self.assertIn(base_branch, warning)
            self.assertIn("feature/x", warning)

    def test_push_failure_warns_with_manual_commands_and_never_calls_pr(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            base_branch = self._feature_branch_with_commits(project_dir)
            tasks = self._tasks(project_dir)
            settings = self._make_settings(project_dir, state_dir)
            reporter = MagicMock()

            with patch.object(runner, "update_changelog"), \
                 patch.object(runner, "update_readme_best_effort"), \
                 patch.object(runner, "git_commit", return_value=None), \
                 patch.object(runner, "push_branch", return_value=False), \
                 patch.object(runner, "open_pull_request") as pr_mock:
                runner._finish_feature_group(base_branch, "feature/x", tasks, settings, reporter)

            pr_mock.assert_not_called()
            reporter.warn.assert_called_once()
            warning = reporter.warn.call_args[0][0]
            self.assertIn("git push -u origin feature/x", warning)


if __name__ == "__main__":
    unittest.main()
