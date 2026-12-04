"""Whole-pipeline end-to-end test for the feature-branch workflow (S-006).

Drives `runner.run_specs` over a synthetic two-feature spec batch against a
real temporary git repo, mocking only the coding boundary (`invoke_agent`,
`git_commit`'s effect, and the best-effort README agent) -- the same boundary
`tests/test_git.py` and `tests/test_runner.py` mock at, rather than faking a
`claude` binary on disk. This proves the full chain -- branch, complete,
document, merge back into base -- holds together across more than one feature
in a single run, and that features **stack** (each merges into base before the
next forks from it), on top of the narrower unit tests in
`tests/test_runner.py` (S-003/S-004/S-005).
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
from harness_core.driver import ClaudeDriver
from harness_core.git import current_branch
from harness_core.state import State
from harness_core.specs import Spec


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
    """See spec S-006: prove the branch -> complete -> document -> merge-back
    pipeline holds together across two features in one run, and that the
    second feature stacks on top of the first."""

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
        # Only the coder prompt carries a "## Spec: <id>" marker; the
        # best-effort README prompt built by `docs.py` doesn't, so it's a
        # harmless no-op here -- this test only asserts on the CHANGELOG.
        match = re.search(r"## Spec: (\S+)", prompt)
        if match:
            (project_dir / f"{match.group(1)}.txt").write_text(
                match.group(1), encoding="utf-8")
        return True, ""

    def _fake_git_commit(self, project_dir, message, spec_id, model="model",
                         bin="claude", driver=None, log_path=None, timeout=60,
                         debug=False, terminal=None, exclude_paths=None):
        _run_git(project_dir, "add", "-A")
        r = _run_git(project_dir, "commit", "-q", "-m", message)
        if r.returncode != 0:
            return None
        return _run_git(project_dir, "rev-parse", "HEAD").stdout.strip()

    def test_two_feature_run_stacks_branches_and_merges_each_into_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            state_dir = Path(tmp) / "state"
            base_branch = _init_repo(project_dir)

            specs = [
                Spec(id="S-1", title="Add search box", verify=None, body="",
                     path=project_dir / "S-1.md", content_hash="h1",
                     branch="feature/a"),
                Spec(id="S-2", title="Wire up search results", verify=None,
                     body="", path=project_dir / "S-2.md", content_hash="h2",
                     branch="feature/a"),
                Spec(id="S-3", title="Add dark mode toggle", verify=None,
                     body="", path=project_dir / "S-3.md", content_hash="h3",
                     branch="feature/b"),
                Spec(id="S-4", title="Persist dark mode preference",
                     verify=None, body="", path=project_dir / "S-4.md",
                     content_hash="h4", branch="feature/b"),
            ]

            settings = self._make_settings(project_dir, state_dir)
            state = State.load(settings.state_path)
            reporter = MagicMock()

            with patch.object(runner, "invoke_agent", side_effect=self._fake_invoke_agent), \
                 patch.object(runner, "run_command", return_value=(0, "ok")), \
                 patch.object(runner, "git_commit", side_effect=self._fake_git_commit), \
                 patch.object(runner, "update_readme_best_effort"):
                exit_code = runner.run_specs(specs, state, settings, reporter)

            self.assertEqual(exit_code, 0)

            # Two separate branches were created, and each finished feature was
            # merged back into base, so the run ends on the base branch.
            branches = _run_git(project_dir, "branch", "--list").stdout
            self.assertIn("feature/a", branches)
            self.assertIn("feature/b", branches)
            self.assertEqual(current_branch(project_dir), base_branch)

            # The base branch now carries both features' CHANGELOG entries...
            base_section = _changelog_unreleased_section(project_dir)
            for entry in ("S-1: Add search box", "S-2: Wire up search results",
                          "S-3: Add dark mode toggle",
                          "S-4: Persist dark mode preference"):
                self.assertIn(entry, base_section)
            # ...via one --no-ff merge commit per feature.
            merges = _run_git(project_dir, "rev-list", "--merges", "--count", "HEAD")
            self.assertEqual(merges.stdout.strip(), "2")

            # feature/a, merged before feature/b existed, carries only group A.
            _run_git(project_dir, "checkout", "-q", "feature/a")
            section_a = _changelog_unreleased_section(project_dir)
            self.assertIn("S-1: Add search box", section_a)
            self.assertIn("S-2: Wire up search results", section_a)
            self.assertNotIn("S-3", section_a)
            self.assertNotIn("S-4", section_a)

            # feature/b was forked from base *after* feature/a landed, so it
            # stacks on top of it: it carries all four entries and all four
            # spec files, including feature/a's.
            _run_git(project_dir, "checkout", "-q", "feature/b")
            section_b = _changelog_unreleased_section(project_dir)
            for entry in ("S-1: Add search box", "S-2: Wire up search results",
                          "S-3: Add dark mode toggle",
                          "S-4: Persist dark mode preference"):
                self.assertIn(entry, section_b)
            for name in ("S-1", "S-2", "S-3", "S-4"):
                self.assertTrue((project_dir / f"{name}.txt").exists())


if __name__ == "__main__":
    unittest.main()
