"""Unit tests for harness_core.pr: commit collection, PR text, and gh calls.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness_core.pr import build_pr_text, commits_since, gh_available, open_pull_request
from harness_core.tasks import Task

_HARNESS_CORE = Path(__file__).resolve().parent.parent / "harness_core"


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
    return _run_git(project_dir, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()


class CommitsSinceTests(unittest.TestCase):
    def test_collects_commits_with_spec_trailers_oldest_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            base = _init_repo(project_dir)
            _run_git(project_dir, "checkout", "-q", "-b", "feature/x")
            (project_dir / "a.txt").write_text("a", encoding="utf-8")
            _run_git(project_dir, "add", "a.txt")
            _run_git(project_dir, "commit", "-q", "-m", "T-1 Add A\n\nSpec: T-1")
            (project_dir / "b.txt").write_text("b", encoding="utf-8")
            _run_git(project_dir, "add", "b.txt")
            _run_git(project_dir, "commit", "-q", "-m", "no trailer commit")

            commits = commits_since(project_dir, base, "feature/x")

            self.assertEqual(len(commits), 2)
            self.assertEqual(commits[0]["subject"], "T-1 Add A")
            self.assertEqual(commits[0]["spec"], "T-1")
            self.assertEqual(commits[1]["subject"], "no trailer commit")
            self.assertIsNone(commits[1]["spec"])

    def test_no_commits_ahead_of_base_returns_empty_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            base = _init_repo(project_dir)

            self.assertEqual(commits_since(project_dir, base, base), [])


class BuildPrTextTests(unittest.TestCase):
    def test_single_task_title_and_body(self):
        tasks = [Task(id="T-1", title="Add OAuth2 login", verify=None, body="",
                     path=Path("T-1.md"), content_hash="h1", branch="feature/x")]
        commits = [{"sha": "abc1234", "subject": "T-1 Add OAuth2 login", "spec": "T-1"}]

        title, body = build_pr_text("feature/x", tasks, commits)

        self.assertEqual(title, "Add OAuth2 login")
        self.assertIn("## Summary", body)
        self.assertIn("## Tasks Completed", body)
        self.assertIn("| T-1 | Add OAuth2 login | abc1234 |", body)

    def test_multi_task_title_lists_every_task(self):
        tasks = [
            Task(id="T-1", title="Add A", verify=None, body="", path=Path("T-1.md"),
                 content_hash="h1", branch="feature/x"),
            Task(id="T-2", title="Add B", verify=None, body="", path=Path("T-2.md"),
                 content_hash="h2", branch="feature/x"),
        ]
        commits = [
            {"sha": "aaa1111", "subject": "T-1 Add A", "spec": "T-1"},
            {"sha": "bbb2222", "subject": "T-2 Add B", "spec": "T-2"},
        ]

        title, body = build_pr_text("feature/x", tasks, commits)

        self.assertIn("Add A", title)
        self.assertIn("Add B", title)
        self.assertIn("| T-1 | Add A | aaa1111 |", body)
        self.assertIn("| T-2 | Add B | bbb2222 |", body)

    def test_commit_without_spec_trailer_uses_placeholder(self):
        tasks = [Task(id="T-1", title="Add A", verify=None, body="", path=Path("T-1.md"),
                     content_hash="h1", branch="feature/x")]
        commits = [{"sha": "ccc3333", "subject": "unrelated commit", "spec": None}]

        _, body = build_pr_text("feature/x", tasks, commits)

        self.assertIn("| -- | unrelated commit | ccc3333 |", body)


class GhCallTests(unittest.TestCase):
    def test_open_pull_request_success_returns_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            def fake_run_capped(cmd, **kwargs):
                return 0, "https://example.com/pr/7\n", "", False

            with patch("harness_core.pr.run_capped", side_effect=fake_run_capped) as mock:
                ok, result = open_pull_request(Path(tmp), "main", "feature/x", "Title", "Body")

            self.assertTrue(ok)
            self.assertEqual(result, "https://example.com/pr/7")
            cmd = mock.call_args[0][0]
            self.assertEqual(cmd[:3], ["gh", "pr", "create"])
            self.assertIn("main", cmd)
            self.assertIn("feature/x", cmd)

    def test_open_pull_request_failure_returns_error_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            def fake_run_capped(cmd, **kwargs):
                return 1, "", "error: not authenticated\n", False

            with patch("harness_core.pr.run_capped", side_effect=fake_run_capped):
                ok, result = open_pull_request(Path(tmp), "main", "feature/x", "Title", "Body")

            self.assertFalse(ok)
            self.assertIn("not authenticated", result)

    def test_gh_available_false_when_command_fails(self):
        with patch("harness_core.pr.subprocess.run") as mock_run:
            mock_run.return_value.returncode = 1
            self.assertFalse(gh_available())

    def test_gh_available_true_when_command_succeeds(self):
        with patch("harness_core.pr.subprocess.run") as mock_run:
            mock_run.return_value.returncode = 0
            self.assertTrue(gh_available())


class NoMergeAuditTests(unittest.TestCase):
    """Regression guard for T-005's hardest requirement: the harness must
    never merge, approve, or close a pull request itself. Scans every module
    that is allowed to shell out to `gh` for those subcommands, so the
    invariant can't reappear silently in a future edit.
    """

    _FORBIDDEN = re.compile(r"gh[^\n]*\bpr\s+(merge|close|review)\b")

    def test_no_module_in_harness_core_invokes_merge_close_or_review(self):
        offenders = []
        for path in sorted(_HARNESS_CORE.glob("*.py")):
            source = path.read_text(encoding="utf-8")
            if self._FORBIDDEN.search(source):
                offenders.append(path.name)
        self.assertEqual(offenders, [])

    def test_open_pull_request_only_ever_shells_out_to_pr_create(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []

            def fake_run_capped(cmd, **kwargs):
                calls.append(cmd)
                return 0, "https://example.com/pr/1\n", "", False

            with patch("harness_core.pr.run_capped", side_effect=fake_run_capped):
                open_pull_request(Path(tmp), "main", "feature/x", "Title", "Body")

            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][:3], ["gh", "pr", "create"])
            self.assertNotIn("merge", calls[0])
            self.assertNotIn("close", calls[0])
            self.assertNotIn("review", calls[0])


if __name__ == "__main__":
    unittest.main()
