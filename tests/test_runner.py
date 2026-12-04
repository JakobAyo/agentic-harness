"""Unit tests for the gate-aggregation logic in `harness_core.runner`.

Run with:  python -m pytest
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from harness_core import runner, telemetry
from harness_core.agent import GATE_SECTION_SEPARATOR
from harness_core.config import Settings
from harness_core.driver import ClaudeDriver
from harness_core.git import current_branch
from harness_core.state import State
from harness_core.specs import Spec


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
        # Sections are joined with the separator the failure-history renderer
        # in agent.py splits on, so each failing gate gets its own budget.
        self.assertEqual(
            report,
            GATE_SECTION_SEPARATOR.join([
                "$ lint\n(exit 1)\n\nlint output boom",
                "$ build\n(exit 2)\n\nbuild output kaboom",
            ]),
        )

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


class ReviewGatingBySpecTypeTests(unittest.TestCase):
    """The reviewer runs only when both the global switch and the spec's
    resolved review weight (see harness_core.specs.review_required) allow it.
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
        )

    def _run_process_spec(self, spec_type: str | None, review_enabled: bool):
        with tempfile.TemporaryDirectory() as d:
            state_dir = Path(d)
            spec = Spec(
                id="S-1", title="Do a thing", verify=["true"], body="",
                path=state_dir / "S-1.md", content_hash="hash", type=spec_type,
            )
            settings = self._make_settings(review_enabled, state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "is_git_repo", return_value=False), \
                 patch.object(runner, "review_acceptance",
                               return_value=(True, "", [])) as review_mock:
                status = runner.process_spec(spec, ["true"], state, settings, reporter)

            self.assertEqual(status, "passed")
            return review_mock

    def test_chore_skips_review_when_globally_enabled(self):
        review_mock = self._run_process_spec("chore", review_enabled=True)
        review_mock.assert_not_called()

    def test_feat_fix_debug_run_review_when_globally_enabled(self):
        for spec_type in ("feat", "fix", "debug"):
            review_mock = self._run_process_spec(spec_type, review_enabled=True)
            review_mock.assert_called_once()

    def test_absent_type_runs_review_when_globally_enabled(self):
        review_mock = self._run_process_spec(None, review_enabled=True)
        review_mock.assert_called_once()

    def test_global_switch_off_overrides_spec_type(self):
        for spec_type in ("feat", "fix", "debug", "chore", None):
            review_mock = self._run_process_spec(spec_type, review_enabled=False)
            review_mock.assert_not_called()


class InvokeAgentStageTests(unittest.TestCase):
    """Spec S-005: the coder's invoke_agent call is tagged with stage="coder"
    for telemetry."""

    def test_passes_stage_coder(self):
        with tempfile.TemporaryDirectory() as d:
            state_dir = Path(d)
            spec = Spec(
                id="S-1", title="Do a thing", verify=["true"], body="",
                path=state_dir / "S-1.md", content_hash="hash",
            )
            settings = Settings(
                specs=Path("/tmp/specs"), project_dir=Path("/tmp/project"),
                state_dir=state_dir, logs_root=state_dir / "logs",
                model="review-model", coding_model="coding-model",
                review_enabled=False, review_panel=1,
                structure_gate_enabled=False, max_attempts=1,
                driver=ClaudeDriver(), claude_bin="claude",
                package_manager="auto", stack="auto", min_coverage=0,
                verify_override=None, max_failure_chars=8000,
                agent_timeout=60, gate_timeout=60, debug=False,
                terminal="x-terminal-emulator", debug_confirm=False,
            )
            state = State.load(settings.state_path)
            reporter = MagicMock()
            mock_invoke = MagicMock(return_value=(True, ""))

            with patch.object(runner, "invoke_agent", mock_invoke), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "is_git_repo", return_value=False):
                runner.process_spec(spec, ["true"], state, settings, reporter)

            self.assertEqual(mock_invoke.call_args.kwargs["stage"], "coder")


class ReviewPanelOverrideTests(unittest.TestCase):
    """A spec's `review_panel` frontmatter value overrides the global
    `settings.review_panel` for that spec's acceptance review only (see
    spec S-004).
    """

    def _make_settings(self, state_dir: Path, review_panel: int) -> Settings:
        return Settings(
            specs=Path("/tmp/specs"),
            project_dir=Path("/tmp/project"),
            state_dir=state_dir,
            logs_root=state_dir / "logs",
            model="review-model",
            coding_model="coding-model",
            review_enabled=True,
            review_panel=review_panel,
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
        )

    def _run_process_spec(self, review_panel_override: int | None, global_panel: int):
        with tempfile.TemporaryDirectory() as d:
            state_dir = Path(d)
            spec = Spec(
                id="S-1", title="Do a thing", verify=["true"], body="",
                path=state_dir / "S-1.md", content_hash="hash",
                review_panel=review_panel_override,
            )
            settings = self._make_settings(state_dir, global_panel)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "is_git_repo", return_value=False), \
                 patch.object(runner, "review_acceptance",
                               return_value=(True, "", [])) as review_mock:
                status = runner.process_spec(spec, ["true"], state, settings, reporter)

            self.assertEqual(status, "passed")
            return review_mock

    def test_spec_override_wins_over_global_panel(self):
        review_mock = self._run_process_spec(review_panel_override=3, global_panel=1)
        # panel_size is the 9th positional arg (index 8): spec, project_dir,
        # model, bin, driver, log, max_chars, timeout, panel_size, debug, terminal
        panel_arg = review_mock.call_args[0][8]
        self.assertEqual(panel_arg, 3)

    def test_spec_without_override_falls_back_to_global_panel(self):
        review_mock = self._run_process_spec(review_panel_override=None, global_panel=1)
        panel_arg = review_mock.call_args[0][8]
        self.assertEqual(panel_arg, 1)


class StructureGateTests(unittest.TestCase):
    """The structure gate sits between the command gates and the acceptance
    review: it runs only when enabled + a git repo + the spec declares an
    enforceable `## Files`, and its FAIL short-circuits the acceptance review
    (the escalation ladder)."""

    _FILES_BODY = "## Files\n\n```text\nsrc/a.ts        -- MODIFY\n```\n"

    def _make_settings(self, state_dir: Path, structure_enabled: bool = True,
                       review_enabled: bool = True) -> Settings:
        return Settings(
            specs=Path("/tmp/specs"),
            project_dir=Path("/tmp/project"),
            state_dir=state_dir,
            logs_root=state_dir / "logs",
            model="review-model",
            coding_model="coding-model",
            review_enabled=review_enabled,
            review_panel=1,
            structure_gate_enabled=structure_enabled,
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
            baseline_gates_enabled=False,
        )

    def _run(self, *, structure_ret=(True, None, True), structure_enabled=True,
             review_enabled=True, has_structure=True, body=None, spec_type=None):
        with tempfile.TemporaryDirectory() as d:
            state_dir = Path(d)
            spec = Spec(
                id="S-1", title="Do a thing", verify=["true"],
                body=self._FILES_BODY if body is None else body,
                path=state_dir / "S-1.md", content_hash="hash", type=spec_type,
            )
            settings = self._make_settings(state_dir, structure_enabled, review_enabled)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "is_git_repo", return_value=True), \
                 patch.object(runner, "has_enforceable_structure",
                               return_value=has_structure), \
                 patch.object(runner, "review_structure",
                               return_value=structure_ret) as struct_mock, \
                 patch.object(runner, "review_acceptance",
                               return_value=(True, "", [])) as review_mock, \
                 patch.object(runner, "git_commit", return_value="abc123def456"):
                status = runner.process_spec(spec, ["true"], state, settings, reporter)
            return status, struct_mock, review_mock

    def test_structure_pass_lets_the_acceptance_review_run(self):
        status, struct_mock, review_mock = self._run(structure_ret=(True, None, True))
        self.assertEqual(status, "passed")
        struct_mock.assert_called_once()
        review_mock.assert_called_once()

    def test_structure_fail_short_circuits_the_acceptance_review(self):
        status, struct_mock, review_mock = self._run(
            structure_ret=(False, "duplicated a.ts", False))
        self.assertEqual(status, "failed")
        struct_mock.assert_called_once()
        review_mock.assert_not_called()

    def test_disabled_gate_skips_structure_but_still_reviews(self):
        status, struct_mock, review_mock = self._run(structure_enabled=False)
        self.assertEqual(status, "passed")
        struct_mock.assert_not_called()
        review_mock.assert_called_once()

    def test_spec_without_a_files_section_skips_structure(self):
        status, struct_mock, review_mock = self._run(
            has_structure=False, body="## Goal\n\nno files section\n")
        self.assertEqual(status, "passed")
        struct_mock.assert_not_called()
        review_mock.assert_called_once()

    def test_chore_skips_both_structure_and_review(self):
        status, struct_mock, review_mock = self._run(spec_type="chore")
        self.assertEqual(status, "passed")
        struct_mock.assert_not_called()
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


class BaselineGateTests(unittest.TestCase):
    """Spec S-018: a gate already red on the clean tree before the coder's
    first attempt (the "baseline") must not fail an attempt, while a gate
    that was green at baseline and later fails still does. The baseline is
    only taken on a clean tree and only when `baseline_gates_enabled`.
    """

    def _make_settings(self, project_dir: Path, state_dir: Path,
                       max_attempts: int = 1,
                       baseline_gates_enabled: bool = True,
                       telemetry_dir: Path | None = None) -> Settings:
        return Settings(
            specs=Path("/tmp/specs"),
            project_dir=project_dir,
            state_dir=state_dir,
            logs_root=state_dir / "logs",
            model="review-model",
            coding_model="coding-model",
            review_enabled=False,
            review_panel=1,
            structure_gate_enabled=False,
            max_attempts=max_attempts,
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
            baseline_gates_enabled=baseline_gates_enabled,
        )

    def test_baseline_failing_gate_does_not_fail_the_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            _init_repo(project_dir)

            settings = self._make_settings(project_dir, state_dir, max_attempts=1)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = Spec(id="S-1", title="Do a thing", verify=["broken-gate"], body="",
                       path=state_dir / "S-1.md", content_hash="hash")

            # "broken-gate" is red on the clean tree at baseline AND stays red
            # during the attempt (the coder never touches it) -- still, since
            # it's the only failing gate and it was already failing at
            # baseline, the attempt must pass.
            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(1, "boom")), \
                 patch.object(runner, "git_commit", return_value=None):
                status = runner.process_spec(spec, ["broken-gate"], state, settings, reporter)

            self.assertEqual(status, "passed")
            reporter.baseline_start.assert_called_once()
            reporter.baseline_result.assert_called_once_with(["broken-gate"])
            reporter.baseline_skipped.assert_not_called()

    def test_baseline_green_gate_that_later_fails_still_fails_the_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            _init_repo(project_dir)

            def fake_run_command(cmd, cwd, log_path, timeout):
                if "baseline" in log_path.name:
                    return (0, "fine at baseline")
                return (1, "regressed")

            settings = self._make_settings(project_dir, state_dir, max_attempts=1)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = Spec(id="S-1", title="Do a thing", verify=["gate"], body="",
                       path=state_dir / "S-1.md", content_hash="hash")

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", side_effect=fake_run_command):
                status = runner.process_spec(spec, ["gate"], state, settings, reporter)

            self.assertEqual(status, "failed")
            reporter.baseline_result.assert_called_once_with([])

    def test_dirty_tree_at_spec_start_skips_the_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            _init_repo(project_dir)
            (project_dir / "dirty.txt").write_text("uncommitted", encoding="utf-8")

            settings = self._make_settings(project_dir, state_dir, max_attempts=1)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = Spec(id="S-1", title="Do a thing", verify=["gate"], body="",
                       path=state_dir / "S-1.md", content_hash="hash")

            # The only gate always fails; with no baseline taken, that failure
            # counts against the attempt exactly like today.
            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(1, "boom")):
                status = runner.process_spec(spec, ["gate"], state, settings, reporter)

            self.assertEqual(status, "failed")
            reporter.baseline_start.assert_not_called()
            reporter.baseline_result.assert_not_called()
            reporter.baseline_skipped.assert_called_once()

    def test_disabled_by_config_takes_no_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            _init_repo(project_dir)

            settings = self._make_settings(project_dir, state_dir, max_attempts=1,
                                           baseline_gates_enabled=False)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = Spec(id="S-1", title="Do a thing", verify=["broken-gate"], body="",
                       path=state_dir / "S-1.md", content_hash="hash")

            # Same "always red" gate as the first test, but with the switch
            # off: today's behaviour is restored exactly -- the failure
            # counts, no baseline is measured at all.
            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(1, "boom")):
                status = runner.process_spec(spec, ["broken-gate"], state, settings, reporter)

            self.assertEqual(status, "failed")
            reporter.baseline_start.assert_not_called()
            reporter.baseline_result.assert_not_called()
            reporter.baseline_skipped.assert_not_called()

    def test_all_gates_green_at_baseline_behaves_exactly_as_before(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            _init_repo(project_dir)

            settings = self._make_settings(project_dir, state_dir, max_attempts=1)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = Spec(id="S-1", title="Do a thing", verify=["true"], body="",
                       path=state_dir / "S-1.md", content_hash="hash")

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", return_value=None):
                status = runner.process_spec(spec, ["true"], state, settings, reporter)

            self.assertEqual(status, "passed")
            reporter.baseline_result.assert_called_once_with([])

    def test_gate_run_events_tag_baseline_and_attempt_runs_distinctly(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            telemetry_dir = Path(tmp) / "telemetry"
            _init_repo(project_dir)

            settings = self._make_settings(project_dir, state_dir, max_attempts=1,
                                           telemetry_dir=telemetry_dir)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = Spec(id="S-1", title="Do a thing", verify=["gate"], body="",
                       path=state_dir / "S-1.md", content_hash="hash")

            # The gate is red at baseline too, so it never counts against the
            # attempt and the spec reaches the commit step -- stub it so the
            # test never shells out to a real agent binary.
            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(1, "boom")), \
                 patch.object(runner, "git_commit", return_value=None):
                runner.process_spec(spec, ["gate"], state, settings, reporter)

            path = telemetry_dir / slug / spec.id / run_id / "events.jsonl"
            events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            gate_events = [e for e in events if e["event_type"] == "gate_run"]
            baseline_events = [e for e in gate_events if e["baseline"]]
            attempt_events = [e for e in gate_events if not e["baseline"]]
            self.assertEqual(len(baseline_events), 1)
            self.assertEqual(len(attempt_events), 1)
            self.assertIsNone(baseline_events[0]["attempt"])
            self.assertEqual(attempt_events[0]["attempt"], 1)


class CommitOutcomeTests(unittest.TestCase):
    """Spec S-015: the three outcomes of `process_spec`'s commit step -- a
    commit made, no commit on a dirty tree, and no commit on a clean tree --
    must be told apart. Only the dirty-tree case is a failure; a spec must
    never be stored as `status: "passed"` when its work never landed.
    """

    def _make_settings(self, project_dir: Path, state_dir: Path,
                       max_attempts: int = 1) -> Settings:
        return Settings(
            specs=Path("/tmp/specs"),
            project_dir=project_dir,
            state_dir=state_dir,
            logs_root=state_dir / "logs",
            model="review-model",
            coding_model="coding-model",
            review_enabled=False,
            review_panel=1,
            structure_gate_enabled=False,
            max_attempts=max_attempts,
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
        )

    def _spec(self, state_dir: Path) -> Spec:
        return Spec(id="S-1", title="Do a thing", verify=["true"], body="",
                    path=state_dir / "S-1.md", content_hash="hash")

    def _fake_git_commit(self, project_dir, message, spec_id, model="model",
                         bin="claude", driver=None, log_path=None, timeout=60,
                         debug=False, terminal=None, exclude_paths=None):
        _run_git(project_dir, "add", "-A")
        _run_git(project_dir, "commit", "-q", "-m", message)
        return _run_git(project_dir, "rev-parse", "HEAD").stdout.strip()

    def _dirtying_invoke_agent(self, prompt, proj, model, *, access, bin,
                               driver, log_path, timeout, log_composition=False,
                               debug=False, terminal=None, stage=None):
        (proj / "a.txt").write_text("a", encoding="utf-8")
        return True, ""

    def test_commit_made_passes_the_spec_and_stores_the_sha(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            _init_repo(project_dir)

            settings = self._make_settings(project_dir, state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = self._spec(state_dir)

            with patch.object(runner, "invoke_agent",
                              side_effect=self._dirtying_invoke_agent), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", side_effect=self._fake_git_commit):
                status = runner.process_spec(spec, ["true"], state, settings, reporter)

            self.assertEqual(status, "passed")
            rec = state.record(spec.id)
            self.assertEqual(rec["status"], "passed")
            self.assertIsNotNone(rec["commit"])
            reporter.committed.assert_called_once()
            self.assertEqual(reporter.committed.call_args[0][0], rec["commit"])
            reporter.commit_uncommitted.assert_not_called()

    def test_no_commit_on_a_dirty_tree_fails_the_attempt_and_retries(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            _init_repo(project_dir)

            settings = self._make_settings(project_dir, state_dir, max_attempts=2)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = self._spec(state_dir)

            with patch.object(runner, "invoke_agent",
                              side_effect=self._dirtying_invoke_agent), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", return_value=None):
                status = runner.process_spec(spec, ["true"], state, settings, reporter)

            # Gates/structure/review were all green, but HEAD never moved and
            # real, uncommitted changes are still sitting in the tree -- that
            # must never be stored as a pass.
            self.assertEqual(status, "failed")
            rec = state.record(spec.id)
            self.assertNotEqual(rec["status"], "passed")
            self.assertIsNone(rec.get("commit"))
            # The retry loop actually ran a second attempt, not just one.
            self.assertEqual(reporter.attempt_start.call_count, 2)
            reporter.commit_uncommitted.assert_called()
            reporter.committed.assert_not_called()

    def test_attempts_log_records_distinct_ascending_per_attempt_times(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            _init_repo(project_dir)

            settings = self._make_settings(project_dir, state_dir, max_attempts=2)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = self._spec(state_dir)

            fake_times = iter(f"T{i:03d}" for i in range(100))
            with patch.object(runner, "invoke_agent",
                              side_effect=self._dirtying_invoke_agent), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", return_value=None), \
                 patch.object(runner, "_now", side_effect=lambda: next(fake_times)):
                status = runner.process_spec(spec, ["true"], state, settings, reporter)

            self.assertEqual(status, "failed")
            rec = state.record(spec.id)
            times = [entry["time"] for entry in rec["attempts_log"]]
            self.assertEqual(len(times), 2)
            self.assertEqual(len(set(times)), len(times))
            self.assertEqual(times, sorted(times))

    def test_no_commit_on_a_clean_tree_is_distinct_and_still_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            _init_repo(project_dir)

            settings = self._make_settings(project_dir, state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = self._spec(state_dir)

            # The coder makes no change at all -- a genuinely clean tree.
            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", return_value=None):
                status = runner.process_spec(spec, ["true"], state, settings, reporter)

            self.assertEqual(status, "passed")
            rec = state.record(spec.id)
            self.assertEqual(rec["status"], "passed")
            self.assertIsNone(rec["commit"])
            reporter.committed.assert_called_once_with(None)
            reporter.commit_uncommitted.assert_not_called()


class FeatureBranchGroupingTests(unittest.TestCase):
    """`run_specs` groups consecutive same-`branch` specs onto one feature
    branch, always forked from the run's starting branch -- exercised
    against a real temporary git repo (see spec S-003).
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
            structure_gate_enabled=False,
            max_attempts=1,
            driver=ClaudeDriver(),
            claude_bin="claude",
            package_manager="auto",
            stack="auto",
            min_coverage=0,
            verify_override=["true"],
            max_failure_chars=8000,
            agent_timeout=60,
            gate_timeout=60,
            debug=False,
            terminal="x-terminal-emulator",
            debug_confirm=False,
            baseline_gates_enabled=False,
        )

    def _fake_invoke_agent(self, prompt, project_dir, model, *, access, bin,
                           driver, log_path, timeout, log_composition=False,
                           debug=False, terminal=None, stage=None):
        spec_id = re.search(r"## Spec: (\S+)", prompt).group(1)
        (project_dir / f"{spec_id}.txt").write_text(spec_id, encoding="utf-8")
        return True, ""

    def _fake_git_commit(self, project_dir, message, spec_id, model="model",
                         bin="claude", driver=None, log_path=None, timeout=60,
                         debug=False, terminal=None, exclude_paths=None):
        _run_git(project_dir, "add", "-A")
        _run_git(project_dir, "commit", "-q", "-m", message)
        return _run_git(project_dir, "rev-parse", "HEAD").stdout.strip()

    def test_features_stack_by_merging_each_group_back_into_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            base_branch = _init_repo(project_dir)

            specs = [
                Spec(id="S-1", title="A1", verify=None, body="",
                     path=project_dir / "S-1.md", content_hash="h1",
                     branch="feature/a"),
                Spec(id="S-2", title="A2", verify=None, body="",
                     path=project_dir / "S-2.md", content_hash="h2",
                     branch="feature/a"),
                Spec(id="S-3", title="B1", verify=None, body="",
                     path=project_dir / "S-3.md", content_hash="h3",
                     branch="feature/b"),
                Spec(id="S-4", title="B2", verify=None, body="",
                     path=project_dir / "S-4.md", content_hash="h4",
                     branch="feature/b"),
            ]

            settings = self._make_settings(project_dir, state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", side_effect=self._fake_invoke_agent), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "update_readme_best_effort"), \
                 patch.object(runner, "git_commit", side_effect=self._fake_git_commit):
                exit_code = runner.run_specs(specs, state, settings, reporter)

            self.assertEqual(exit_code, 0)
            # Each finished feature is merged back into base, so the run ends
            # on the base branch, not on the last feature's branch.
            self.assertEqual(current_branch(project_dir), base_branch)

            # The base branch now carries every feature's work.
            for name in ("S-1", "S-2", "S-3", "S-4"):
                self.assertTrue((project_dir / f"{name}.txt").exists())

            # feature/b was forked from base *after* feature/a merged, so it
            # builds on top of feature/a -- the whole point of stacking.
            _run_git(project_dir, "checkout", "-q", "feature/b")
            for name in ("S-1", "S-2", "S-3", "S-4"):
                self.assertTrue((project_dir / f"{name}.txt").exists())

            # feature/a, merged before feature/b existed, has only group A.
            _run_git(project_dir, "checkout", "-q", "feature/a")
            self.assertTrue((project_dir / "S-1.txt").exists())
            self.assertFalse((project_dir / "S-3.txt").exists())

            # Each merge was --no-ff: base has one merge commit per feature.
            _run_git(project_dir, "checkout", "-q", base_branch)
            merges = _run_git(project_dir, "rev-list", "--merges", "--count", "HEAD")
            self.assertEqual(merges.stdout.strip(), "2")

    def test_branchless_run_never_switches_branches(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            base_branch = _init_repo(project_dir)

            specs = [
                Spec(id="S-1", title="A1", verify=None, body="",
                     path=project_dir / "S-1.md", content_hash="h1"),
                Spec(id="S-2", title="A2", verify=None, body="",
                     path=project_dir / "S-2.md", content_hash="h2"),
            ]

            settings = self._make_settings(project_dir, state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", side_effect=self._fake_invoke_agent), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", side_effect=self._fake_git_commit), \
                 patch.object(runner, "checkout_branch", return_value=None) as switch_mock:
                exit_code = runner.run_specs(specs, state, settings, reporter)

            self.assertEqual(exit_code, 0)
            switch_mock.assert_not_called()
            self.assertEqual(current_branch(project_dir), base_branch)
            self.assertTrue((project_dir / "S-1.txt").exists())
            self.assertTrue((project_dir / "S-2.txt").exists())

    def test_halt_on_mid_group_failure_stops_further_branch_switches(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            _init_repo(project_dir)

            specs = [
                Spec(id="S-1", title="A1", verify=["check-S-1"], body="",
                     path=project_dir / "S-1.md", content_hash="h1",
                     branch="feature/a"),
                Spec(id="S-2", title="A2", verify=["check-S-2"], body="",
                     path=project_dir / "S-2.md", content_hash="h2",
                     branch="feature/a"),
                Spec(id="S-3", title="A3", verify=["check-S-3"], body="",
                     path=project_dir / "S-3.md", content_hash="h3",
                     branch="feature/a"),
                Spec(id="S-4", title="B1", verify=["check-S-4"], body="",
                     path=project_dir / "S-4.md", content_hash="h4",
                     branch="feature/b"),
                Spec(id="S-5", title="B2", verify=["check-S-5"], body="",
                     path=project_dir / "S-5.md", content_hash="h5",
                     branch="feature/b"),
            ]

            def fake_run_command(cmd, cwd, log_path, timeout):
                return (1, "boom") if cmd == "check-S-2" else (0, "ok")

            settings = self._make_settings(project_dir, state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", side_effect=self._fake_invoke_agent), \
                 patch.object(runner, "run_command", side_effect=fake_run_command), \
                 patch.object(runner, "git_commit", side_effect=self._fake_git_commit), \
                 patch.object(runner, "checkout_branch", return_value=None) as switch_mock:
                exit_code = runner.run_specs(specs, state, settings, reporter)

            self.assertEqual(exit_code, 1)

            # S-1, before the mid-group failure, ran; nothing scheduled after
            # S-2 (the halted spec) did -- neither the rest of its own group
            # nor the next feature group.
            self.assertTrue((project_dir / "S-1.txt").exists())
            self.assertFalse((project_dir / "S-3.txt").exists())
            self.assertFalse((project_dir / "S-4.txt").exists())
            self.assertFalse((project_dir / "S-5.txt").exists())

            # Only entering feature/a switched branches (base, then
            # feature/a); feature/b, the next group scheduled after the
            # halted spec, was never named in a checkout_branch call.
            switched_branches = [call.args[1] for call in switch_mock.call_args_list]
            self.assertEqual(switched_branches.count("feature/a"), 1)
            self.assertNotIn("feature/b", switched_branches)
            self.assertEqual(switch_mock.call_count, 2)

    def test_run_halts_when_the_feature_branch_checkout_fails(self):
        # A failed checkout must not let the spec run (and commit) on the
        # base branch: the run halts before the spec is processed.
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            base_branch = _init_repo(project_dir)
            base_head = _run_git(project_dir, "rev-parse", "HEAD").stdout.strip()

            specs = [
                Spec(id="S-1", title="A1", verify=None, body="",
                     path=project_dir / "S-1.md", content_hash="h1",
                     branch="feature/a"),
            ]

            settings = self._make_settings(project_dir, state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            def failing_checkout(proj, branch, base=None):
                return None if branch == base_branch else "git checkout of 'feature/a' failed: boom"

            with patch.object(runner, "invoke_agent", side_effect=self._fake_invoke_agent) as agent_mock, \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", side_effect=self._fake_git_commit) as commit_mock, \
                 patch.object(runner, "checkout_branch", side_effect=failing_checkout):
                exit_code = runner.run_specs(specs, state, settings, reporter)

            self.assertEqual(exit_code, 1)
            agent_mock.assert_not_called()
            commit_mock.assert_not_called()
            reporter.run_halted.assert_called_once_with("S-1")
            warning = reporter.warn.call_args.args[0]
            self.assertIn("could not switch to branch 'feature/a'", warning)
            self.assertIn("boom", warning)
            self.assertEqual(current_branch(project_dir), base_branch)
            self.assertEqual(
                _run_git(project_dir, "rev-parse", "HEAD").stdout.strip(), base_head)

    def test_real_checkout_failure_halts_the_run(self):
        # End-to-end with real git: an untracked file that the feature branch
        # tracks with different content blocks `git checkout`.
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            base_branch = _init_repo(project_dir)
            _run_git(project_dir, "checkout", "-q", "-b", "feature/a")
            (project_dir / "clash.txt").write_text("branch\n", encoding="utf-8")
            _run_git(project_dir, "add", "clash.txt")
            _run_git(project_dir, "commit", "-q", "-m", "clash")
            _run_git(project_dir, "checkout", "-q", base_branch)
            (project_dir / "clash.txt").write_text("local\n", encoding="utf-8")

            specs = [
                Spec(id="S-1", title="A1", verify=None, body="",
                     path=project_dir / "S-1.md", content_hash="h1",
                     branch="feature/a"),
            ]
            settings = self._make_settings(project_dir, state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", side_effect=self._fake_invoke_agent) as agent_mock, \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", side_effect=self._fake_git_commit):
                exit_code = runner.run_specs(specs, state, settings, reporter)

            self.assertEqual(exit_code, 1)
            agent_mock.assert_not_called()
            self.assertEqual(current_branch(project_dir), base_branch)
            self.assertIn("git checkout of 'feature/a' failed",
                          reporter.warn.call_args.args[0])

    def test_run_halts_when_a_feature_merge_back_fails(self):
        # A failed merge is fatal: later features fork from base, so a base
        # missing this feature would corrupt the whole downstream stack.
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            _init_repo(project_dir)

            specs = [
                Spec(id="S-1", title="A1", verify=None, body="",
                     path=project_dir / "S-1.md", content_hash="h1",
                     branch="feature/a"),
            ]

            settings = self._make_settings(project_dir, state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", side_effect=self._fake_invoke_agent), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "update_readme_best_effort"), \
                 patch.object(runner, "git_commit", side_effect=self._fake_git_commit), \
                 patch.object(runner, "merge_branch", return_value=None):
                exit_code = runner.run_specs(specs, state, settings, reporter)

            self.assertEqual(exit_code, 1)
            reporter.run_halted.assert_called_once()


class FeatureCompletionDocsTests(unittest.TestCase):
    """Once every spec in a feature group passes, the harness updates
    CHANGELOG.md and makes one best-effort README.md attempt, committing the
    result before the next group starts (see spec S-004).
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
            structure_gate_enabled=False,
            max_attempts=1,
            driver=ClaudeDriver(),
            claude_bin="claude",
            package_manager="auto",
            stack="auto",
            min_coverage=0,
            verify_override=["true"],
            max_failure_chars=8000,
            agent_timeout=60,
            gate_timeout=60,
            debug=False,
            terminal="x-terminal-emulator",
            debug_confirm=False,
        )

    def _fake_invoke_agent(self, prompt, project_dir, model, *, access, bin,
                           driver, log_path, timeout, log_composition=False,
                           debug=False, terminal=None, stage=None):
        match = re.search(r"## Spec: (\S+)", prompt)
        if match:
            (project_dir / f"{match.group(1)}.txt").write_text(match.group(1), encoding="utf-8")
        return True, ""

    def _fake_git_commit(self, project_dir, message, spec_id, model="model",
                         bin="claude", driver=None, log_path=None, timeout=60,
                         debug=False, terminal=None, exclude_paths=None):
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

            specs = [
                Spec(id="S-1", title="A1", verify=None, body="",
                     path=project_dir / "S-1.md", content_hash="h1",
                     branch="feature/a"),
                Spec(id="S-2", title="A2", verify=None, body="",
                     path=project_dir / "S-2.md", content_hash="h2",
                     branch="feature/a"),
            ]

            settings = self._make_settings(project_dir, state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", side_effect=self._fake_invoke_agent), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", side_effect=self._fake_git_commit), \
                 patch.object(runner, "update_changelog") as changelog_mock, \
                 patch.object(runner, "update_readme_best_effort") as readme_mock:
                exit_code = runner.run_specs(specs, state, settings, reporter)

            self.assertEqual(exit_code, 0)
            changelog_mock.assert_called_once()
            self.assertEqual(changelog_mock.call_args[0][1], specs)
            readme_mock.assert_called_once()
            self.assertEqual(readme_mock.call_args[0][1], specs)

    def test_branchless_run_never_touches_readme_or_changelog(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            _init_repo(project_dir)

            specs = [
                Spec(id="S-1", title="A1", verify=None, body="",
                     path=project_dir / "S-1.md", content_hash="h1"),
                Spec(id="S-2", title="A2", verify=None, body="",
                     path=project_dir / "S-2.md", content_hash="h2"),
            ]

            settings = self._make_settings(project_dir, state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", side_effect=self._fake_invoke_agent), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", side_effect=self._fake_git_commit), \
                 patch.object(runner, "update_changelog") as changelog_mock, \
                 patch.object(runner, "update_readme_best_effort") as readme_mock:
                exit_code = runner.run_specs(specs, state, settings, reporter)

            self.assertEqual(exit_code, 0)
            changelog_mock.assert_not_called()
            readme_mock.assert_not_called()
            self.assertFalse((project_dir / "CHANGELOG.md").exists())


class FeatureMergeBackTests(unittest.TestCase):
    """Once a feature group's docs are committed, `_finish_feature_group`
    merges the branch back into the base branch with a `--no-ff` merge commit
    (so features stack and the graph stays legible), and falls back to a
    warning + manual commands if the merge fails.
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
            structure_gate_enabled=False,
            max_attempts=1,
            driver=ClaudeDriver(),
            claude_bin="claude",
            package_manager="auto",
            stack="auto",
            min_coverage=0,
            verify_override=["true"],
            max_failure_chars=8000,
            agent_timeout=60,
            gate_timeout=60,
            debug=False,
            terminal="x-terminal-emulator",
            debug_confirm=False,
        )

    def _feature_branch_with_commits(self, project_dir: Path) -> str:
        base_branch = _init_repo(project_dir)
        _run_git(project_dir, "checkout", "-q", "-b", "feature/x")
        (project_dir / "a.txt").write_text("a", encoding="utf-8")
        _run_git(project_dir, "add", "a.txt")
        _run_git(project_dir, "commit", "-q", "-m", "S-1 Add A\n\nSpec: S-1")
        (project_dir / "b.txt").write_text("b", encoding="utf-8")
        _run_git(project_dir, "add", "b.txt")
        _run_git(project_dir, "commit", "-q", "-m", "S-2 Add B\n\nSpec: S-2")
        return base_branch

    def _specs(self, project_dir: Path) -> list[Spec]:
        return [
            Spec(id="S-1", title="Add A", verify=None, body="",
                 path=project_dir / "S-1.md", content_hash="h1", branch="feature/x"),
            Spec(id="S-2", title="Add B", verify=None, body="",
                 path=project_dir / "S-2.md", content_hash="h2", branch="feature/x"),
        ]

    def test_successful_merge_lands_the_branch_on_base_and_reports_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            base_branch = self._feature_branch_with_commits(project_dir)
            specs = self._specs(project_dir)
            settings = self._make_settings(project_dir, state_dir)
            reporter = MagicMock()

            with patch.object(runner, "update_changelog"), \
                 patch.object(runner, "update_readme_best_effort"), \
                 patch.object(runner, "git_commit", return_value=None):
                ok = runner._finish_feature_group(
                    base_branch, "feature/x", specs, settings, reporter)

            self.assertTrue(ok)
            # Merge landed on base and left us there.
            self.assertEqual(current_branch(project_dir), base_branch)
            self.assertTrue((project_dir / "a.txt").exists())
            self.assertTrue((project_dir / "b.txt").exists())
            # --no-ff: HEAD is a merge commit (two parents).
            parents = _run_git(project_dir, "rev-list", "--parents", "-n", "1", "HEAD")
            self.assertEqual(len(parents.stdout.split()), 3)
            reporter.feature_merged.assert_called_once()
            merged_branch, merged_into = reporter.feature_merged.call_args[0][:2]
            self.assertEqual(merged_branch, "feature/x")
            self.assertEqual(merged_into, base_branch)
            reporter.warn.assert_not_called()

    def test_merge_failure_returns_false_and_warns_with_manual_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            base_branch = self._feature_branch_with_commits(project_dir)
            specs = self._specs(project_dir)
            settings = self._make_settings(project_dir, state_dir)
            reporter = MagicMock()

            with patch.object(runner, "update_changelog"), \
                 patch.object(runner, "update_readme_best_effort"), \
                 patch.object(runner, "git_commit", return_value=None), \
                 patch.object(runner, "merge_branch", return_value=None):
                ok = runner._finish_feature_group(
                    base_branch, "feature/x", specs, settings, reporter)

            self.assertFalse(ok)
            reporter.feature_merged.assert_not_called()
            reporter.warn.assert_called_once()
            warning = reporter.warn.call_args[0][0]
            self.assertIn("git merge --no-ff feature/x", warning)
            self.assertIn(base_branch, warning)


class DebugModeSettingsFlowThroughTests(unittest.TestCase):
    """settings.debug and settings.terminal are forwarded to every agent call
    site in process_spec() and _finish_feature_group() (spec S-009)."""

    _FILES_BODY = "## Files\n\n```text\nsrc/a.ts        -- MODIFY\n```\n"

    def _make_settings(self, state_dir: Path, debug: bool = True,
                       terminal: str = "test-terminal",
                       debug_confirm: bool = False) -> Settings:
        return Settings(
            specs=Path("/tmp/specs"),
            project_dir=Path("/tmp/project"),
            state_dir=state_dir,
            logs_root=state_dir / "logs",
            model="review-model",
            coding_model="coding-model",
            review_enabled=True,
            review_panel=1,
            structure_gate_enabled=True,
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
            debug=debug,
            terminal=terminal,
            debug_confirm=debug_confirm,
            baseline_gates_enabled=False,
        )

    def test_debug_and_terminal_forwarded_to_review_structure(self):
        with tempfile.TemporaryDirectory() as d:
            state_dir = Path(d)
            spec = Spec(
                id="S-1", title="Do a thing", verify=["true"],
                body=self._FILES_BODY,
                path=state_dir / "S-1.md", content_hash="hash",
            )
            settings = self._make_settings(state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "is_git_repo", return_value=True), \
                 patch.object(runner, "has_enforceable_structure", return_value=True), \
                 patch.object(runner, "review_structure",
                               return_value=(True, None, True)) as struct_mock, \
                 patch.object(runner, "review_acceptance",
                               return_value=(True, None, [])), \
                 patch.object(runner, "git_commit", return_value=None), \
                 patch.object(runner, "working_tree_clean", return_value=True):
                runner.process_spec(spec, ["true"], state, settings, reporter)

            # Call: review_structure(spec, project_dir, model, bin, driver,
            #                        log, max_chars, timeout, debug, terminal)
            args = struct_mock.call_args[0]
            self.assertEqual(args[8], True)           # debug
            self.assertEqual(args[9], "test-terminal")  # terminal

    def test_debug_and_terminal_forwarded_to_review_acceptance(self):
        with tempfile.TemporaryDirectory() as d:
            state_dir = Path(d)
            spec = Spec(
                id="S-1", title="Do a thing", verify=["true"], body="",
                path=state_dir / "S-1.md", content_hash="hash",
            )
            settings = self._make_settings(state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "is_git_repo", return_value=False), \
                 patch.object(runner, "review_acceptance",
                               return_value=(True, None, [])) as review_mock, \
                 patch.object(runner, "git_commit", return_value=None):
                runner.process_spec(spec, ["true"], state, settings, reporter)

            # Call: review_acceptance(spec, project_dir, model, bin, driver,
            #                         log, max_chars, timeout, panel, debug, terminal)
            args = review_mock.call_args[0]
            self.assertEqual(args[9], True)            # debug
            self.assertEqual(args[10], "test-terminal") # terminal

    def test_debug_and_terminal_forwarded_to_git_commit_in_process_spec(self):
        with tempfile.TemporaryDirectory() as d:
            state_dir = Path(d)
            spec = Spec(
                id="S-1", title="Do a thing", verify=["true"], body="",
                path=state_dir / "S-1.md", content_hash="hash",
            )
            settings = self._make_settings(state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "is_git_repo", return_value=True), \
                 patch.object(runner, "review_acceptance",
                               return_value=(True, None, [])), \
                 patch.object(runner, "git_commit",
                               return_value="abc123") as commit_mock:
                runner.process_spec(spec, ["true"], state, settings, reporter)

            # Call: git_commit(project_dir, message, spec_id, model, bin,
            #                  driver, log, timeout, debug, terminal)
            args = commit_mock.call_args[0]
            self.assertEqual(args[8], True)            # debug
            self.assertEqual(args[9], "test-terminal") # terminal

    def test_debug_and_terminal_forwarded_to_update_readme_and_docs_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            _init_repo(project_dir)

            settings = Settings(
                specs=Path("/tmp/specs"),
                project_dir=project_dir,
                state_dir=state_dir,
                logs_root=state_dir / "logs",
                model="review-model",
                coding_model="coding-model",
                review_enabled=False,
                review_panel=1,
                structure_gate_enabled=False,
                max_attempts=1,
                driver=ClaudeDriver(),
                claude_bin="claude",
                package_manager="auto",
                stack="auto",
                min_coverage=0,
                verify_override=["true"],
                max_failure_chars=8000,
                agent_timeout=60,
                gate_timeout=60,
                debug=True,
                terminal="test-terminal",
                debug_confirm=False,
            )

            specs = [
                Spec(id="S-1", title="A1", verify=None, body="",
                     path=project_dir / "S-1.md", content_hash="h1",
                     branch="feature/a"),
            ]
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", return_value=None) as commit_mock, \
                 patch.object(runner, "update_readme_best_effort") as readme_mock, \
                 patch.object(runner, "merge_branch", return_value="abc123"):
                runner.run_specs(specs, state, settings, reporter)

            # update_readme_best_effort must receive debug=True and terminal="test-terminal".
            readme_args = list(readme_mock.call_args[0]) + list(readme_mock.call_args[1].values())
            self.assertIn(True, readme_args)
            self.assertIn("test-terminal", readme_args)

            # The docs git_commit (inside _finish_feature_group) must also receive them.
            docs_commit_calls = commit_mock.call_args_list
            self.assertTrue(len(docs_commit_calls) >= 1)
            last_commit_args = (list(docs_commit_calls[-1][0])
                                + list(docs_commit_calls[-1][1].values()))
            self.assertIn(True, last_commit_args)
            self.assertIn("test-terminal", last_commit_args)

    def test_debug_confirm_forwarded_to_review_structure(self):
        with tempfile.TemporaryDirectory() as d:
            state_dir = Path(d)
            spec = Spec(
                id="S-1", title="Do a thing", verify=["true"],
                body=self._FILES_BODY,
                path=state_dir / "S-1.md", content_hash="hash",
            )
            settings = self._make_settings(state_dir, debug_confirm=True)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "is_git_repo", return_value=True), \
                 patch.object(runner, "has_enforceable_structure", return_value=True), \
                 patch.object(runner, "review_structure",
                               return_value=(True, None, True)) as struct_mock, \
                 patch.object(runner, "review_acceptance",
                               return_value=(True, None, [])), \
                 patch.object(runner, "git_commit", return_value=None), \
                 patch.object(runner, "working_tree_clean", return_value=True):
                runner.process_spec(spec, ["true"], state, settings, reporter)

            # Call: review_structure(spec, project_dir, model, bin, driver,
            #                        log, max_chars, timeout, debug, terminal,
            #                        debug_confirm)
            args = struct_mock.call_args[0]
            self.assertEqual(args[10], True)  # debug_confirm

    def test_debug_confirm_forwarded_to_review_acceptance(self):
        with tempfile.TemporaryDirectory() as d:
            state_dir = Path(d)
            spec = Spec(
                id="S-1", title="Do a thing", verify=["true"], body="",
                path=state_dir / "S-1.md", content_hash="hash",
            )
            settings = self._make_settings(state_dir, debug_confirm=True)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "is_git_repo", return_value=False), \
                 patch.object(runner, "review_acceptance",
                               return_value=(True, None, [])) as review_mock, \
                 patch.object(runner, "git_commit", return_value=None):
                runner.process_spec(spec, ["true"], state, settings, reporter)

            # Call: review_acceptance(spec, project_dir, model, bin, driver,
            #                         log, max_chars, timeout, panel, debug,
            #                         terminal, debug_confirm)
            args = review_mock.call_args[0]
            self.assertEqual(args[11], True)  # debug_confirm


class TelemetryTests(unittest.TestCase):
    """Spec S-006: telemetry is attributed to the running spec/attempt, gates
    emit `gate_run`, and `process_spec` emits exactly one `spec_outcome` per
    run, on both exits."""

    def _make_settings(self, project_dir: Path, state_dir: Path, telemetry_dir: Path,
                       max_attempts: int = 1) -> Settings:
        return Settings(
            specs=Path("/tmp/specs"),
            project_dir=project_dir,
            state_dir=state_dir,
            logs_root=state_dir / "logs",
            model="review-model",
            coding_model="coding-model",
            review_enabled=False,
            review_panel=1,
            structure_gate_enabled=False,
            max_attempts=max_attempts,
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

    def _events(self, telemetry_dir: Path, slug: str, spec_id: str, run_id: str) -> list[dict]:
        path = telemetry_dir / slug / spec_id / run_id / "events.jsonl"
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def _run_events(self, telemetry_dir: Path, slug: str, run_id: str) -> list[dict]:
        path = telemetry_dir / slug / "_runs" / run_id / "events.jsonl"
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_gate_run_emitted_for_every_gate_pass_and_fail(self):
        with tempfile.TemporaryDirectory() as d:
            state_dir = Path(d) / "state"
            telemetry_dir = Path(d) / "telemetry"
            project_dir = Path("/tmp/project")
            settings = self._make_settings(project_dir, state_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)

            spec = Spec(id="S-1", title="Do a thing", verify=["cmd-ok", "cmd-bad"],
                       body="", path=state_dir / "S-1.md", content_hash="hash")
            state = State.load(settings.state_path)
            reporter = MagicMock()

            def fake_run_command(cmd, cwd, log_path, timeout):
                return (0, "fine") if cmd == "cmd-ok" else (1, "boom")

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", side_effect=fake_run_command), \
                 patch.object(runner, "is_git_repo", return_value=False):
                status = runner.process_spec(spec, ["cmd-ok", "cmd-bad"], state,
                                             settings, reporter)

            self.assertEqual(status, "failed")
            events = self._events(telemetry_dir, slug, spec.id, run_id)
            gate_events = [e for e in events if e["event_type"] == "gate_run"]
            self.assertEqual(len(gate_events), 2)

            ok_event = next(e for e in gate_events if e["cmd"] == "cmd-ok")
            self.assertEqual(ok_event["index"], 0)
            self.assertEqual(ok_event["exit_code"], 0)
            self.assertTrue(ok_event["passed"])
            self.assertIsInstance(ok_event["duration_s"], float)
            self.assertEqual(ok_event["output_chars"], len("fine"))
            self.assertTrue(Path(ok_event["log_path"]).is_absolute())
            self.assertTrue(ok_event["log_path"].endswith("attempt-1.verify-0.log"))

            bad_event = next(e for e in gate_events if e["cmd"] == "cmd-bad")
            self.assertEqual(bad_event["index"], 1)
            self.assertEqual(bad_event["exit_code"], 1)
            self.assertFalse(bad_event["passed"])
            self.assertEqual(bad_event["output_chars"], len("boom"))
            self.assertTrue(bad_event["log_path"].endswith("attempt-1.verify-1.log"))

    def test_spec_outcome_emitted_once_on_pass_path(self):
        with tempfile.TemporaryDirectory() as d:
            state_dir = Path(d) / "state"
            telemetry_dir = Path(d) / "telemetry"
            project_dir = Path("/tmp/project")
            settings = self._make_settings(project_dir, state_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)

            spec = Spec(id="S-1", title="Do a thing", verify=["true"],
                       body="", path=state_dir / "S-1.md", content_hash="hash")
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "is_git_repo", return_value=False):
                status = runner.process_spec(spec, ["true"], state, settings, reporter)

            self.assertEqual(status, "passed")
            events = self._events(telemetry_dir, slug, spec.id, run_id)
            outcomes = [e for e in events if e["event_type"] == "spec_outcome"]
            self.assertEqual(len(outcomes), 1)

            outcome = outcomes[0]
            self.assertEqual(outcome["status"], "passed")
            self.assertEqual(outcome["attempts_used"], 1)
            self.assertEqual(outcome["max_attempts"], 1)
            self.assertIsNone(outcome["commit_sha"])
            self.assertIsNone(outcome["branch"])
            self.assertIsInstance(outcome["total_wall_s"], float)
            self.assertEqual(outcome["last_failed_cmds"], [])
            self.assertIsNone(outcome["structure_ok"])
            self.assertIsNone(outcome["review_ok"])
            self.assertTrue(Path(outcome["log_dir"]).is_absolute())

            # The event's attempts figure agrees with what state.json stores.
            rec = state.record(spec.id)
            self.assertEqual(rec["attempts"], outcome["attempts_used"])

    def test_spec_outcome_emitted_once_on_exhausted_attempts_path(self):
        with tempfile.TemporaryDirectory() as d:
            state_dir = Path(d) / "state"
            telemetry_dir = Path(d) / "telemetry"
            project_dir = Path("/tmp/project")
            settings = self._make_settings(project_dir, state_dir, telemetry_dir,
                                           max_attempts=2)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)

            spec = Spec(id="S-1", title="Do a thing", verify=["false"],
                       body="", path=state_dir / "S-1.md", content_hash="hash")
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(1, "boom")), \
                 patch.object(runner, "is_git_repo", return_value=False):
                status = runner.process_spec(spec, ["false"], state, settings, reporter)

            self.assertEqual(status, "failed")
            events = self._events(telemetry_dir, slug, spec.id, run_id)
            outcomes = [e for e in events if e["event_type"] == "spec_outcome"]
            self.assertEqual(len(outcomes), 1)

            outcome = outcomes[0]
            self.assertEqual(outcome["status"], "failed")
            self.assertEqual(outcome["attempts_used"], 2)
            self.assertEqual(outcome["max_attempts"], 2)
            self.assertIsNone(outcome["commit_sha"])
            self.assertEqual(outcome["last_failed_cmds"], ["false"])

            rec = state.record(spec.id)
            self.assertEqual(rec["attempts"], outcome["attempts_used"])

    def test_envelope_spec_id_and_attempt_correct_across_two_attempts(self):
        with tempfile.TemporaryDirectory() as d:
            state_dir = Path(d) / "state"
            telemetry_dir = Path(d) / "telemetry"
            project_dir = Path("/tmp/project")
            settings = self._make_settings(project_dir, state_dir, telemetry_dir,
                                           max_attempts=2)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)

            spec = Spec(id="S-2", title="Do a thing", verify=["flaky"],
                       body="", path=state_dir / "S-2.md", content_hash="hash-2")
            state = State.load(settings.state_path)
            reporter = MagicMock()

            def fake_run_command(cmd, cwd, log_path, timeout):
                # Fails on attempt 1's log path, passes on attempt 2's.
                return (1, "boom") if "attempt-1." in log_path.name else (0, "ok")

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", side_effect=fake_run_command), \
                 patch.object(runner, "is_git_repo", return_value=False):
                status = runner.process_spec(spec, ["flaky"], state, settings, reporter)

            self.assertEqual(status, "passed")
            events = self._events(telemetry_dir, slug, spec.id, run_id)
            gate_events = sorted((e for e in events if e["event_type"] == "gate_run"),
                                 key=lambda e: e["attempt"])
            self.assertEqual([e["attempt"] for e in gate_events], [1, 2])
            for e in events:
                self.assertEqual(e["spec_id"], "S-2")
                self.assertEqual(e["spec_content_hash"], "hash-2")

    def test_context_cleared_after_process_spec_routes_to_runs_file(self):
        with tempfile.TemporaryDirectory() as d:
            state_dir = Path(d) / "state"
            telemetry_dir = Path(d) / "telemetry"
            project_dir = Path("/tmp/project")
            settings = self._make_settings(project_dir, state_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)

            spec = Spec(id="S-1", title="Do a thing", verify=["true"],
                       body="", path=state_dir / "S-1.md", content_hash="hash")
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "is_git_repo", return_value=False):
                runner.process_spec(spec, ["true"], state, settings, reporter)

            self.assertIsNone(telemetry._spec_id)

            telemetry.emit("after_spec_marker")

            spec_events = self._events(telemetry_dir, slug, spec.id, run_id)
            self.assertFalse(any(e["event_type"] == "after_spec_marker"
                                 for e in spec_events))

            run_events = self._run_events(telemetry_dir, slug, run_id)
            marker = next(e for e in run_events if e["event_type"] == "after_spec_marker")
            self.assertIsNone(marker["spec_id"])

    def test_context_cleared_even_when_process_spec_raises(self):
        with tempfile.TemporaryDirectory() as d:
            state_dir = Path(d) / "state"
            telemetry_dir = Path(d) / "telemetry"
            project_dir = Path("/tmp/project")
            settings = self._make_settings(project_dir, state_dir, telemetry_dir)
            telemetry.begin_run(settings)

            spec = Spec(id="S-1", title="Do a thing", verify=["true"],
                       body="", path=state_dir / "S-1.md", content_hash="hash")
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", side_effect=RuntimeError("boom")), \
                 patch.object(runner, "is_git_repo", return_value=False):
                with self.assertRaises(RuntimeError):
                    runner.process_spec(spec, ["true"], state, settings, reporter)

            self.assertIsNone(telemetry._spec_id)
            self.assertIsNone(telemetry._attempt)


class AttemptEndDiffAndSignalTests(unittest.TestCase):
    """Spec S-008: after every coder step the harness writes a plain diff of
    the target project's working tree and records per-attempt no-progress
    signals (files touched, failure-report hash/similarity) on one
    `attempt_end` telemetry event."""

    def _make_settings(self, project_dir: Path, state_dir: Path, telemetry_dir: Path,
                       max_attempts: int = 1) -> Settings:
        return Settings(
            specs=Path("/tmp/specs"),
            project_dir=project_dir,
            state_dir=state_dir,
            logs_root=state_dir / "logs",
            model="review-model",
            coding_model="coding-model",
            review_enabled=False,
            review_panel=1,
            structure_gate_enabled=False,
            max_attempts=max_attempts,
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
            baseline_gates_enabled=False,
        )

    def _events(self, telemetry_dir: Path, slug: str, spec_id: str, run_id: str) -> list[dict]:
        path = telemetry_dir / slug / spec_id / run_id / "events.jsonl"
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_diff_file_contains_a_tracked_and_an_untracked_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            telemetry_dir = Path(tmp) / "telemetry"
            _init_repo(project_dir)

            def fake_invoke_agent(prompt, proj, model, *, access, bin, driver,
                                  log_path, timeout, log_composition=False,
                                  debug=False, terminal=None, stage=None):
                (proj / "README.md").write_text("changed\n", encoding="utf-8")
                (proj / "new.txt").write_text("brand new\n", encoding="utf-8")
                return True, ""

            settings = self._make_settings(project_dir, state_dir, telemetry_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = Spec(id="S-1", title="Do a thing", verify=["true"], body="",
                       path=state_dir / "S-1.md", content_hash="hash")

            with patch.object(runner, "invoke_agent", side_effect=fake_invoke_agent), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", return_value=None), \
                 patch.object(runner, "working_tree_clean", return_value=True):
                status = runner.process_spec(spec, ["true"], state, settings, reporter)

            self.assertEqual(status, "passed")
            diff_path = next((state_dir / "logs" / "S-1").rglob("attempt-1.diff"))
            content = diff_path.read_text(encoding="utf-8")
            self.assertIn("README.md", content)
            self.assertIn("-hello", content)
            self.assertIn("+changed", content)
            self.assertIn("new.txt", content)
            self.assertIn("brand new", content)

    def test_diff_truncated_at_the_cap_with_marker_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            telemetry_dir = Path(tmp) / "telemetry"
            _init_repo(project_dir)

            def fake_invoke_agent(prompt, proj, model, *, access, bin, driver,
                                  log_path, timeout, log_composition=False,
                                  debug=False, terminal=None, stage=None):
                (proj / "big.txt").write_text("x" * 6_000_000, encoding="utf-8")
                return True, ""

            settings = self._make_settings(project_dir, state_dir, telemetry_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = Spec(id="S-1", title="Do a thing", verify=["true"], body="",
                       path=state_dir / "S-1.md", content_hash="hash")

            with patch.object(runner, "invoke_agent", side_effect=fake_invoke_agent), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", return_value=None):
                runner.process_spec(spec, ["true"], state, settings, reporter)

            diff_path = next((state_dir / "logs" / "S-1").rglob("attempt-1.diff"))
            data = diff_path.read_bytes()
            self.assertLessEqual(len(data), runner._DIFF_CAP_BYTES)
            self.assertTrue(data.decode("utf-8").endswith(runner._DIFF_TRUNCATION_LINE))

    def test_no_diff_file_and_null_related_fields_outside_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            telemetry_dir = Path(tmp) / "telemetry"
            project_dir = Path("/tmp/project")

            settings = self._make_settings(project_dir, state_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = Spec(id="S-1", title="Do a thing", verify=["true"], body="",
                       path=state_dir / "S-1.md", content_hash="hash")

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "is_git_repo", return_value=False):
                runner.process_spec(spec, ["true"], state, settings, reporter)

            logs_dir = state_dir / "logs"
            self.assertFalse(logs_dir.exists() and any(logs_dir.rglob("attempt-1.diff")))
            events = self._events(telemetry_dir, slug, spec.id, run_id)
            attempt_end = next(e for e in events if e["event_type"] == "attempt_end")
            self.assertIsNone(attempt_end["diff_path"])
            self.assertIsNone(attempt_end["files_changed_by_coder"])

    def test_files_changed_by_coder_counts_zero_one_and_two(self):
        cases = [
            ("zero", lambda proj: None, 0),
            ("one", lambda proj: (proj / "a.txt").write_text("a", encoding="utf-8"), 1),
            ("two", lambda proj: [(proj / n).write_text(n, encoding="utf-8")
                                  for n in ("a.txt", "b.txt")], 2),
        ]
        for name, mutate, expected in cases:
            with self.subTest(name=name):
                with tempfile.TemporaryDirectory() as tmp:
                    project_dir = Path(tmp) / "project"
                    project_dir.mkdir()
                    state_dir = Path(tmp) / "state"
                    telemetry_dir = Path(tmp) / "telemetry"
                    _init_repo(project_dir)

                    def fake_invoke_agent(prompt, proj, model, *, access, bin, driver,
                                          log_path, timeout, log_composition=False,
                                          debug=False, terminal=None, stage=None,
                                          _mutate=mutate):
                        _mutate(proj)
                        return True, ""

                    settings = self._make_settings(project_dir, state_dir, telemetry_dir)
                    run_id = telemetry.begin_run(settings)
                    slug = telemetry.project_slug(project_dir)
                    state = State.load(settings.state_path)
                    reporter = MagicMock()
                    spec = Spec(id="S-1", title="Do a thing", verify=["true"], body="",
                               path=state_dir / "S-1.md", content_hash="hash")

                    with patch.object(runner, "invoke_agent", side_effect=fake_invoke_agent), \
                         patch.object(runner, "run_command", return_value=(0, "ok")), \
                         patch.object(runner, "git_commit", return_value=None):
                        runner.process_spec(spec, ["true"], state, settings, reporter)

                    events = self._events(telemetry_dir, slug, spec.id, run_id)
                    attempt_end = next(e for e in events if e["event_type"] == "attempt_end")
                    self.assertEqual(attempt_end["files_changed_by_coder"], expected)

    def test_identical_failure_across_attempts_differing_only_in_digits_and_ansi(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            telemetry_dir = Path(tmp) / "telemetry"
            _init_repo(project_dir)

            def fake_run_command(cmd, cwd, log_path, timeout):
                if "attempt-1." in log_path.name:
                    return (1, "\x1b[31mFAILED\x1b[0m tests/test_x.py:12 (0.5s)")
                return (1, "\x1b[31mFAILED\x1b[0m tests/test_x.py:99 (3.1s)")

            settings = self._make_settings(project_dir, state_dir, telemetry_dir,
                                           max_attempts=2)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = Spec(id="S-1", title="Do a thing", verify=["mycmd"], body="",
                       path=state_dir / "S-1.md", content_hash="hash")

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", side_effect=fake_run_command):
                status = runner.process_spec(spec, ["mycmd"], state, settings, reporter)

            self.assertEqual(status, "failed")
            events = self._events(telemetry_dir, slug, spec.id, run_id)
            attempt_ends = sorted((e for e in events if e["event_type"] == "attempt_end"),
                                  key=lambda e: e["attempt"])
            self.assertEqual(len(attempt_ends), 2)
            first, second = attempt_ends
            self.assertIsNotNone(first["failure_report_hash"])
            self.assertEqual(first["failure_report_hash"], second["failure_report_hash"])
            self.assertTrue(second["identical_to_previous"])
            self.assertEqual(second["failure_similarity_to_previous"], 1.0)

    def test_genuinely_different_failure_differs_in_hash_and_similarity(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            telemetry_dir = Path(tmp) / "telemetry"
            _init_repo(project_dir)

            def fake_run_command(cmd, cwd, log_path, timeout):
                if "attempt-1." in log_path.name:
                    return (1, "AssertionError: expected 1 got 2")
                return (1, "TypeError: cannot concatenate str and int")

            settings = self._make_settings(project_dir, state_dir, telemetry_dir,
                                           max_attempts=2)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = Spec(id="S-1", title="Do a thing", verify=["mycmd"], body="",
                       path=state_dir / "S-1.md", content_hash="hash")

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", side_effect=fake_run_command):
                status = runner.process_spec(spec, ["mycmd"], state, settings, reporter)

            self.assertEqual(status, "failed")
            events = self._events(telemetry_dir, slug, spec.id, run_id)
            attempt_ends = sorted((e for e in events if e["event_type"] == "attempt_end"),
                                  key=lambda e: e["attempt"])
            first, second = attempt_ends
            self.assertNotEqual(first["failure_report_hash"], second["failure_report_hash"])
            self.assertFalse(second["identical_to_previous"])
            self.assertLess(second["failure_similarity_to_previous"], 1.0)

    def test_null_signals_on_the_first_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            telemetry_dir = Path(tmp) / "telemetry"
            _init_repo(project_dir)

            settings = self._make_settings(project_dir, state_dir, telemetry_dir,
                                           max_attempts=1)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = Spec(id="S-1", title="Do a thing", verify=["mycmd"], body="",
                       path=state_dir / "S-1.md", content_hash="hash")

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(1, "boom")):
                status = runner.process_spec(spec, ["mycmd"], state, settings, reporter)

            self.assertEqual(status, "failed")
            events = self._events(telemetry_dir, slug, spec.id, run_id)
            attempt_end = next(e for e in events if e["event_type"] == "attempt_end")
            self.assertIsNotNone(attempt_end["failure_report_hash"])
            self.assertIsNone(attempt_end["failure_similarity_to_previous"])
            self.assertIsNone(attempt_end["identical_to_previous"])

    def test_null_signals_on_a_passing_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            telemetry_dir = Path(tmp) / "telemetry"
            _init_repo(project_dir)

            settings = self._make_settings(project_dir, state_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = Spec(id="S-1", title="Do a thing", verify=["true"], body="",
                       path=state_dir / "S-1.md", content_hash="hash")

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", return_value=None):
                status = runner.process_spec(spec, ["true"], state, settings, reporter)

            self.assertEqual(status, "passed")
            events = self._events(telemetry_dir, slug, spec.id, run_id)
            attempt_end = next(e for e in events if e["event_type"] == "attempt_end")
            self.assertTrue(attempt_end["passed"])
            self.assertIsNone(attempt_end["failure_report_hash"])
            self.assertIsNone(attempt_end["failure_similarity_to_previous"])
            self.assertIsNone(attempt_end["identical_to_previous"])

    def test_attempt_end_event_shape_on_a_passing_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            telemetry_dir = Path(tmp) / "telemetry"
            _init_repo(project_dir)

            def fake_invoke_agent(prompt, proj, model, *, access, bin, driver,
                                  log_path, timeout, log_composition=False,
                                  debug=False, terminal=None, stage=None):
                (proj / "a.txt").write_text("a", encoding="utf-8")
                return True, ""

            settings = self._make_settings(project_dir, state_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = Spec(id="S-1", title="Do a thing", verify=["true"], body="",
                       path=state_dir / "S-1.md", content_hash="hash")

            with patch.object(runner, "invoke_agent", side_effect=fake_invoke_agent), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", return_value=None), \
                 patch.object(runner, "working_tree_clean", return_value=True):
                status = runner.process_spec(spec, ["true"], state, settings, reporter)

            self.assertEqual(status, "passed")
            events = self._events(telemetry_dir, slug, spec.id, run_id)
            attempt_end = next(e for e in events if e["event_type"] == "attempt_end")

            self.assertEqual(attempt_end["attempt"], 1)
            self.assertTrue(attempt_end["coder_ok"])
            self.assertTrue(attempt_end["gates_ok"])
            self.assertIsNone(attempt_end["structure_ok"])
            self.assertIsNone(attempt_end["review_ok"])
            self.assertTrue(attempt_end["passed"])
            self.assertEqual(attempt_end["failed_cmds"], [])
            self.assertIsInstance(attempt_end["attempt_wall_s"], float)
            self.assertEqual(attempt_end["files_changed_by_coder"], 1)

            diff_file = next((state_dir / "logs" / "S-1").rglob("attempt-1.diff"))
            self.assertEqual(Path(attempt_end["diff_path"]), diff_file.resolve())


class StallAbortTests(unittest.TestCase):
    """Spec S-016: a spec whose coder stops making progress -- consecutive
    attempts that each change no files and repeat the previous attempt's
    failure at/above `runner.STALL_SIMILARITY_THRESHOLD` -- aborts before
    burning every remaining attempt, distinctly from one that simply
    exhausts `max_attempts`.
    """

    def _make_settings(self, project_dir: Path, state_dir: Path,
                       telemetry_dir: Path | None = None,
                       max_attempts: int = 10) -> Settings:
        return Settings(
            specs=Path("/tmp/specs"),
            project_dir=project_dir,
            state_dir=state_dir,
            logs_root=state_dir / "logs",
            model="review-model",
            coding_model="coding-model",
            review_enabled=False,
            review_panel=1,
            structure_gate_enabled=False,
            max_attempts=max_attempts,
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
            baseline_gates_enabled=False,
        )

    def test_repeated_zero_change_identical_failure_aborts_before_max_attempts(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            telemetry_dir = Path(tmp) / "telemetry"
            _init_repo(project_dir)

            settings = self._make_settings(project_dir, state_dir, telemetry_dir,
                                           max_attempts=10)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = Spec(id="S-1", title="Do a thing", verify=["mycmd"], body="",
                       path=state_dir / "S-1.md", content_hash="hash")

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command",
                               return_value=(1, "AssertionError: same failure every time")):
                status = runner.process_spec(spec, ["mycmd"], state, settings, reporter)

            self.assertEqual(status, "failed")
            rec = state.record(spec.id)
            self.assertNotEqual(rec["status"], "passed")
            # One baseline attempt (nothing to compare against yet) plus
            # STALL_THRESHOLD_ATTEMPTS consecutive stalled ones -- well short
            # of max_attempts=10.
            self.assertEqual(rec["attempts"], runner.STALL_THRESHOLD_ATTEMPTS + 1)
            self.assertLess(rec["attempts"], 10)
            reporter.spec_stalled.assert_called_once()
            reporter.spec_failed.assert_not_called()

            path = telemetry_dir / slug / spec.id / run_id / "events.jsonl"
            events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            outcome = next(e for e in events if e["event_type"] == "spec_outcome")
            self.assertEqual(outcome["status"], "failed")
            self.assertTrue(outcome["stalled"])

    def test_attempt_that_changes_files_does_not_abort(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            _init_repo(project_dir)

            def fake_invoke_agent(prompt, proj, model, *, access, bin, driver,
                                  log_path, timeout, log_composition=False,
                                  debug=False, terminal=None, stage=None):
                # A different file each attempt: files_changed_by_coder is
                # never zero, so the no-progress streak can never build even
                # though the gate fails identically every time.
                n = re.search(r"attempt-(\d+)\.", Path(log_path).name).group(1)
                (proj / f"f{n}.txt").write_text(n, encoding="utf-8")
                return True, ""

            settings = self._make_settings(project_dir, state_dir, max_attempts=5)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = Spec(id="S-1", title="Do a thing", verify=["mycmd"], body="",
                       path=state_dir / "S-1.md", content_hash="hash")

            with patch.object(runner, "invoke_agent", side_effect=fake_invoke_agent), \
                 patch.object(runner, "run_command",
                               return_value=(1, "AssertionError: same failure every time")):
                status = runner.process_spec(spec, ["mycmd"], state, settings, reporter)

            self.assertEqual(status, "failed")
            rec = state.record(spec.id)
            self.assertEqual(rec["attempts"], 5)
            reporter.spec_stalled.assert_not_called()
            reporter.spec_failed.assert_called_once()

    def test_materially_different_failure_does_not_abort(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            _init_repo(project_dir)

            messages = [
                "AssertionError: expected 1 got 2",
                "TypeError: cannot concatenate str and int",
                "KeyError: 'foo'",
                "ValueError: invalid literal for int()",
                "IndexError: list index out of range",
            ]

            def fake_run_command(cmd, cwd, log_path, timeout):
                n = int(re.search(r"attempt-(\d+)\.", log_path.name).group(1))
                return (1, messages[(n - 1) % len(messages)])

            settings = self._make_settings(project_dir, state_dir, max_attempts=5)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = Spec(id="S-1", title="Do a thing", verify=["mycmd"], body="",
                       path=state_dir / "S-1.md", content_hash="hash")

            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", side_effect=fake_run_command):
                status = runner.process_spec(spec, ["mycmd"], state, settings, reporter)

            self.assertEqual(status, "failed")
            rec = state.record(spec.id)
            self.assertEqual(rec["attempts"], 5)
            reporter.spec_stalled.assert_not_called()
            reporter.spec_failed.assert_called_once()

    def test_pass_on_a_later_attempt_is_unaffected_by_a_partial_stall_streak(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            _init_repo(project_dir)

            def fake_run_command(cmd, cwd, log_path, timeout):
                n = int(re.search(r"attempt-(\d+)\.", log_path.name).group(1))
                if n < 3:
                    return (1, "AssertionError: same failure every time")
                return (0, "ok")

            settings = self._make_settings(project_dir, state_dir, max_attempts=5)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = Spec(id="S-1", title="Do a thing", verify=["mycmd"], body="",
                       path=state_dir / "S-1.md", content_hash="hash")

            # Two identical failures build a partial streak (below
            # STALL_THRESHOLD_ATTEMPTS), then attempt 3 passes outright.
            with patch.object(runner, "invoke_agent", return_value=(True, "")), \
                 patch.object(runner, "run_command", side_effect=fake_run_command), \
                 patch.object(runner, "git_commit", return_value=None):
                status = runner.process_spec(spec, ["mycmd"], state, settings, reporter)

            self.assertEqual(status, "passed")
            rec = state.record(spec.id)
            self.assertEqual(rec["status"], "passed")
            self.assertEqual(rec["attempts"], 3)
            reporter.spec_stalled.assert_not_called()
            reporter.spec_passed.assert_called_once()


class SpecBundleFinalisationTests(unittest.TestCase):
    """Spec S-009: process_spec's finally clause turns the spec's telemetry
    directory into a self-contained bundle (logs/, spec.md, state-record.json,
    settings.json) and appends one line to the root index.jsonl -- on the
    pass path, the fail path, and even when an exception propagates."""

    def setUp(self):
        telemetry.reset_for_tests()
        self.addCleanup(telemetry.reset_for_tests)

    def _make_settings(self, project_dir: Path, state_dir: Path, telemetry_dir: Path,
                       max_attempts: int = 1) -> Settings:
        return Settings(
            specs=Path("/tmp/specs"),
            project_dir=project_dir,
            state_dir=state_dir,
            logs_root=state_dir / "logs",
            model="review-model",
            coding_model="coding-model",
            review_enabled=False,
            review_panel=1,
            structure_gate_enabled=False,
            max_attempts=max_attempts,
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

    def _write_spec(self, state_dir: Path, spec_id: str = "S-1",
                    title: str = "Do a thing") -> Spec:
        state_dir.mkdir(parents=True, exist_ok=True)
        text = f"## Goal\n\n{spec_id} body text.\n"
        path = state_dir / f"{spec_id}.md"
        path.write_text(text, encoding="utf-8")
        return Spec(id=spec_id, title=title, verify=["true"], body=text, path=path,
                   content_hash="hash-" + spec_id)

    def _bundle(self, telemetry_dir: Path, slug: str, spec_id: str, run_id: str) -> Path:
        return telemetry_dir / slug / spec_id / run_id

    def _index_lines(self, telemetry_dir: Path) -> list[dict]:
        path = telemetry_dir / "index.jsonl"
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def _fake_invoke_agent(self, prompt, proj, model, *, access, bin, driver,
                           log_path, timeout, log_composition=False,
                           debug=False, terminal=None, stage=None):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("coder log", encoding="utf-8")
        return True, ""

    def _fake_run_command(self, cmd, cwd, log_path, timeout, code=0, output="ok"):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(f"$ {cmd}\n\n{output}\n", encoding="utf-8")
        return code, output

    def test_bundle_after_a_passing_spec(self):
        with tempfile.TemporaryDirectory() as d:
            project_dir = Path(d) / "project"
            state_dir = Path(d) / "state"
            telemetry_dir = Path(d) / "telemetry"
            settings = self._make_settings(project_dir, state_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = self._write_spec(state_dir)

            with patch.object(runner, "invoke_agent", side_effect=self._fake_invoke_agent), \
                 patch.object(runner, "run_command", side_effect=self._fake_run_command), \
                 patch.object(runner, "is_git_repo", return_value=False):
                status = runner.process_spec(spec, ["true"], state, settings, reporter,
                                             stack_name="python")

            self.assertEqual(status, "passed")
            bundle = self._bundle(telemetry_dir, slug, spec.id, run_id)

            self.assertTrue((bundle / "logs" / "attempt-1.claude.log").is_file())
            self.assertEqual((bundle / "spec.md").read_bytes(), spec.path.read_bytes())

            rec = state.record(spec.id)
            state_record = json.loads((bundle / "state-record.json").read_text(encoding="utf-8"))
            self.assertEqual(state_record, rec)
            self.assertEqual(state_record["status"], "passed")

            settings_json = json.loads((bundle / "settings.json").read_text(encoding="utf-8"))
            for key in ("harness_version", "python_version", "platform", "driver",
                       "review_model", "coding_model", "review_panel", "review_enabled",
                       "structure_gate_enabled", "max_attempts", "agent_timeout",
                       "gate_timeout", "max_failure_chars", "stack", "gates",
                       "project_dir", "project_slug", "state_dir", "debug",
                       "debug_confirm", "telemetry_dir", "run_id"):
                self.assertIn(key, settings_json)
            self.assertEqual(settings_json["gates"], ["true"])
            self.assertEqual(settings_json["stack"], "python")
            self.assertEqual(settings_json["run_id"], run_id)
            self.assertNotIn("telegram", json.dumps(settings_json).lower())

            index_entries = self._index_lines(telemetry_dir)
            self.assertEqual(len(index_entries), 1)
            self.assertEqual(index_entries[0]["spec_id"], spec.id)
            self.assertEqual(index_entries[0]["status"], "passed")
            self.assertEqual(index_entries[0]["bundle_path"], f"{slug}/{spec.id}/{run_id}")

    def test_bundle_after_a_failing_spec(self):
        with tempfile.TemporaryDirectory() as d:
            project_dir = Path(d) / "project"
            state_dir = Path(d) / "state"
            telemetry_dir = Path(d) / "telemetry"
            settings = self._make_settings(project_dir, state_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = self._write_spec(state_dir)

            def failing_run_command(cmd, cwd, log_path, timeout):
                return self._fake_run_command(cmd, cwd, log_path, timeout,
                                              code=1, output="boom")

            with patch.object(runner, "invoke_agent", side_effect=self._fake_invoke_agent), \
                 patch.object(runner, "run_command", side_effect=failing_run_command), \
                 patch.object(runner, "is_git_repo", return_value=False):
                status = runner.process_spec(spec, ["true"], state, settings, reporter,
                                             stack_name="python")

            self.assertEqual(status, "failed")
            bundle = self._bundle(telemetry_dir, slug, spec.id, run_id)

            self.assertTrue((bundle / "logs" / "attempt-1.verify-0.log").is_file())
            self.assertEqual((bundle / "spec.md").read_bytes(), spec.path.read_bytes())

            rec = state.record(spec.id)
            state_record = json.loads((bundle / "state-record.json").read_text(encoding="utf-8"))
            self.assertEqual(state_record, rec)
            self.assertEqual(state_record["status"], "failed")

            self.assertTrue((bundle / "settings.json").is_file())
            index_entries = self._index_lines(telemetry_dir)
            self.assertEqual(len(index_entries), 1)
            self.assertEqual(index_entries[0]["status"], "failed")

    def test_bundle_written_even_when_process_spec_raises(self):
        with tempfile.TemporaryDirectory() as d:
            project_dir = Path(d) / "project"
            state_dir = Path(d) / "state"
            telemetry_dir = Path(d) / "telemetry"
            settings = self._make_settings(project_dir, state_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec = self._write_spec(state_dir)

            with patch.object(runner, "invoke_agent", side_effect=RuntimeError("boom")), \
                 patch.object(runner, "is_git_repo", return_value=False):
                with self.assertRaises(RuntimeError):
                    runner.process_spec(spec, ["true"], state, settings, reporter,
                                        stack_name="python")

            bundle = self._bundle(telemetry_dir, slug, spec.id, run_id)
            self.assertEqual((bundle / "spec.md").read_bytes(), spec.path.read_bytes())

            rec = state.record(spec.id)
            state_record = json.loads((bundle / "state-record.json").read_text(encoding="utf-8"))
            self.assertEqual(state_record, rec)
            self.assertEqual(state_record["status"], "in_progress")
            self.assertTrue((bundle / "settings.json").is_file())

            index_entries = self._index_lines(telemetry_dir)
            self.assertEqual(len(index_entries), 1)
            self.assertEqual(index_entries[0]["status"], "in_progress")

    def test_two_specs_in_one_run_append_two_index_lines(self):
        with tempfile.TemporaryDirectory() as d:
            project_dir = Path(d) / "project"
            state_dir = Path(d) / "state"
            telemetry_dir = Path(d) / "telemetry"
            settings = self._make_settings(project_dir, state_dir, telemetry_dir)
            telemetry.begin_run(settings)
            state = State.load(settings.state_path)
            reporter = MagicMock()
            spec1 = self._write_spec(state_dir, "S-1")
            spec2 = self._write_spec(state_dir, "S-2")

            with patch.object(runner, "invoke_agent", side_effect=self._fake_invoke_agent), \
                 patch.object(runner, "run_command", side_effect=self._fake_run_command), \
                 patch.object(runner, "is_git_repo", return_value=False):
                runner.process_spec(spec1, ["true"], state, settings, reporter,
                                    stack_name="python")
                runner.process_spec(spec2, ["true"], state, settings, reporter,
                                    stack_name="python")

            index_entries = self._index_lines(telemetry_dir)
            self.assertEqual(len(index_entries), 2)
            self.assertEqual({e["spec_id"] for e in index_entries}, {"S-1", "S-2"})


if __name__ == "__main__":
    unittest.main()


class StateExclusionTests(unittest.TestCase):
    """The commit step is told to keep the harness state dir out of git."""

    def _settings(self, project_dir: Path, state_dir: Path):
        return SimpleNamespace(project_dir=project_dir, state_dir=state_dir)

    def test_state_dir_inside_project_is_excluded_by_relative_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            self.assertEqual(
                runner._state_exclusions(self._settings(project, project / ".harness")),
                [".harness"])
            self.assertEqual(
                runner._state_exclusions(self._settings(project, project / "build" / "st")),
                ["build/st"])

    def test_state_dir_outside_project_adds_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "p"
            self.assertEqual(
                runner._state_exclusions(self._settings(project, Path(tmp) / "state")), [])
            self.assertEqual(runner._state_exclusions(self._settings(project, project)), [])
