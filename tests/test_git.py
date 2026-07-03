"""Unit tests for `harness_core.git.git_commit`.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness_core.git import current_branch, git_commit, push_branch, switch_branch


def _fake_run_capped(cmd, **kwargs):
    return 0, "committed", "", False


def _run(project_dir, *args):
    return subprocess.run(
        ["git", *args], cwd=str(project_dir), capture_output=True, text=True,
    )


def _init_repo(project_dir: Path) -> str:
    """Init a throwaway repo with one commit; returns the initial branch name."""
    _run(project_dir, "init", "-q")
    _run(project_dir, "config", "user.email", "test@example.com")
    _run(project_dir, "config", "user.name", "Test")
    (project_dir / "README.md").write_text("hello\n", encoding="utf-8")
    _run(project_dir, "add", "README.md")
    _run(project_dir, "commit", "-q", "-m", "initial commit")
    return current_branch(project_dir)


class SpecTrailerTests(unittest.TestCase):
    def test_prompt_includes_spec_trailer_for_task_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            captured = {}

            def fake_run_capped(cmd, **kwargs):
                captured["cmd"] = cmd
                return 0, "committed", "", False

            with patch("harness_core.git.run_capped", side_effect=fake_run_capped):
                git_commit(Path(tmp), "T-011 Record the driving spec id", "T-011")

            prompt = captured["cmd"][2]
            self.assertIn("Spec: T-011", prompt)

    def test_trailer_reflects_the_given_spec_id_not_hardcoded(self):
        with tempfile.TemporaryDirectory() as tmp:
            captured = {}

            def fake_run_capped(cmd, **kwargs):
                captured["cmd"] = cmd
                return 0, "committed", "", False

            with patch("harness_core.git.run_capped", side_effect=fake_run_capped):
                git_commit(Path(tmp), "some message", "T-042")

            prompt = captured["cmd"][2]
            self.assertIn("Spec: T-042", prompt)
            self.assertNotIn("Spec: T-011", prompt)


class BranchHelperTests(unittest.TestCase):
    def test_switch_branch_checks_out_an_existing_branch(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            base = _init_repo(project_dir)
            _run(project_dir, "branch", "existing-feature")

            ok = switch_branch(project_dir, "existing-feature")

            self.assertTrue(ok)
            self.assertEqual(current_branch(project_dir), "existing-feature")
            self.assertNotEqual(base, "existing-feature")

    def test_switch_branch_creates_a_new_branch_from_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            base = _init_repo(project_dir)

            ok = switch_branch(project_dir, "feature/new-thing", base=base)

            self.assertTrue(ok)
            self.assertEqual(current_branch(project_dir), "feature/new-thing")

            # Idempotent: switching to it again (e.g. a resumed run) doesn't error.
            ok_again = switch_branch(project_dir, "feature/new-thing", base=base)
            self.assertTrue(ok_again)
            self.assertEqual(current_branch(project_dir), "feature/new-thing")

    def test_push_branch_fails_gracefully_with_no_remote(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            base = _init_repo(project_dir)

            ok = push_branch(project_dir, base)

            self.assertFalse(ok)

    def test_current_branch_returns_none_when_not_a_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(current_branch(Path(tmp)))

    def test_current_branch_returns_none_when_detached(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            _init_repo(project_dir)
            sha = _run(project_dir, "rev-parse", "HEAD").stdout.strip()

            _run(project_dir, "checkout", sha)

            self.assertIsNone(current_branch(project_dir))


if __name__ == "__main__":
    unittest.main()
