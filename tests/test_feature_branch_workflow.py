"""Whole-pipeline end-to-end test for the feature-branch workflow (T-006).

Drives `runner.run_tasks` over a synthetic two-feature task batch against a
real temporary git repo, mocking only the coding/review/PR-tooling boundary
(`invoke_claude`, `git_commit`'s effect, `push_branch`, `open_pull_request`)
-- the same boundary `tests/test_git.py` and `tests/test_runner.py` mock at,
rather than faking `claude`/`gh` binaries on disk. This proves the full
chain -- branch, complete, document, push, open a PR -- holds together across
more than one feature in a single run, on top of the narrower unit tests in
`tests/test_runner.py` (T-003/T-004/T-005) and `tests/test_pr.py`.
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


def _run_git(project_dir: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=str(project_dir), capture_output=True, text=True,
    )


def _init_repo(project_dir: Path) -> str:
    """Init a throwaway repo with a CHANGELOG.md; returns the base branch name."""
    _run_git(project_dir, "init", "-q")
    _run_git(project_dir, "config", "user.email", "test@example.com")
    _run_git(project_dir, "config", "user.name", "Test")
    (project_dir / "README.md").write_text("hello\n", encoding="utf-8")
    (project_dir / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [0.1.0] - 2026-01-01\n\n### Added\n- Initial.\n",
        encoding="utf-8",
    )
    _run_git(project_dir, "add", "README.md", "CHANGELOG.md")
    _run_git(project_dir, "commit", "-q", "-m", "initial commit")
    return current_branch(project_dir)


def _changelog_unreleased_section(project_dir: Path) -> str:
    text = (project_dir / "CHANGELOG.md").read_text(encoding="utf-8")
    start = text.index("## [Unreleased]")
    next_heading = re.search(r"^## \[\d", text[start + 1:], re.MULTILINE)
    end = start + 1 + next_heading.start() if next_heading else len(text)
    return text[start:end]


class FeatureBranchWorkflowEndToEndTest(unittest.TestCase):
    """See task T-006: prove the branch -> complete -> document -> push -> PR
    pipeline holds together across two features in one run."""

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
        # Only the coder prompt carries a "## Task: <id>" marker; the
        # best-effort README prompt built by `docs.py` doesn't, so it's a
        # harmless no-op here -- this test only asserts on the CHANGELOG.
        match = re.search(r"## Task: (\S+)", prompt)
        if match:
            (project_dir / f"{match.group(1)}.txt").write_text(
                match.group(1), encoding="utf-8")
        return True, ""

    def _fake_git_commit(self, project_dir, message, spec_id, claude_bin="claude",
                         log_path=None, timeout=60):
        _run_git(project_dir, "add", "-A")
        r = _run_git(project_dir, "commit", "-q", "-m", message)
        if r.returncode != 0:
            return None
        return _run_git(project_dir, "rev-parse", "HEAD").stdout.strip()

    def test_two_feature_run_creates_branches_changelogs_and_pr_attempts(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            base_branch = _init_repo(project_dir)

            tasks = [
                Task(id="T-1", title="Add search box", verify=None, body="",
                     path=project_dir / "T-1.md", content_hash="h1",
                     branch="feature/a"),
                Task(id="T-2", title="Wire up search results", verify=None,
                     body="", path=project_dir / "T-2.md", content_hash="h2",
                     branch="feature/a"),
                Task(id="T-3", title="Add dark mode toggle", verify=None,
                     body="", path=project_dir / "T-3.md", content_hash="h3",
                     branch="feature/b"),
                Task(id="T-4", title="Persist dark mode preference",
                     verify=None, body="", path=project_dir / "T-4.md",
                     content_hash="h4", branch="feature/b"),
            ]

            settings = self._make_settings(project_dir, state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            pr_calls: list[dict] = []

            def fake_open_pull_request(project_dir, base, branch, title, body,
                                       gh_bin="gh"):
                pr_calls.append({"base": base, "branch": branch})
                return True, f"https://example.com/pr/{len(pr_calls)}"

            with patch.object(runner, "invoke_claude", side_effect=self._fake_invoke_claude), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", side_effect=self._fake_git_commit), \
                 patch.object(runner, "update_readme_best_effort"), \
                 patch.object(runner, "push_branch", return_value=True) as push_mock, \
                 patch.object(runner, "open_pull_request", side_effect=fake_open_pull_request):
                exit_code = runner.run_tasks(tasks, state, settings, reporter)

            self.assertEqual(exit_code, 0)

            # Two separate branches were created off the base branch.
            branches = _run_git(project_dir, "branch", "--list").stdout
            self.assertIn("feature/a", branches)
            self.assertIn("feature/b", branches)

            # A push + PR attempt was made for each feature.
            self.assertEqual(
                push_mock.call_args_list,
                [((project_dir, "feature/a"),), ((project_dir, "feature/b"),)],
            )
            self.assertEqual(len(pr_calls), 2)
            # The second feature's PR targets the base branch, not feature/a.
            self.assertEqual(pr_calls[0], {"base": base_branch, "branch": "feature/a"})
            self.assertEqual(pr_calls[1], {"base": base_branch, "branch": "feature/b"})

            # Each feature branch has its own "Unreleased" CHANGELOG entry,
            # and doesn't carry the other feature's entry.
            _run_git(project_dir, "checkout", "-q", "feature/a")
            section_a = _changelog_unreleased_section(project_dir)
            self.assertIn("T-1: Add search box", section_a)
            self.assertIn("T-2: Wire up search results", section_a)
            self.assertNotIn("T-3", section_a)
            self.assertNotIn("T-4", section_a)

            _run_git(project_dir, "checkout", "-q", "feature/b")
            section_b = _changelog_unreleased_section(project_dir)
            self.assertIn("T-3: Add dark mode toggle", section_b)
            self.assertIn("T-4: Persist dark mode preference", section_b)
            self.assertNotIn("T-1", section_b)
            self.assertNotIn("T-2", section_b)

            # feature/b was branched from the base branch, not from
            # feature/a: it never picked up feature/a's CHANGELOG entry, and
            # the base branch itself never picked up either feature's work.
            _run_git(project_dir, "checkout", "-q", base_branch)
            base_text = (project_dir / "CHANGELOG.md").read_text(encoding="utf-8")
            self.assertNotIn("## [Unreleased]", base_text)


if __name__ == "__main__":
    unittest.main()
