"""Unit tests for `harness_core.git.git_commit`.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from harness_core.driver import ClaudeDriver
from harness_core.git import (
    branch_name_error,
    changed_paths,
    checkout_branch,
    current_branch,
    git_commit,
    merge_branch,
    switch_branch,
    tree_fingerprint,
    working_tree_diff,
)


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
    def test_prompt_includes_spec_trailer_for_spec_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            captured = {}

            def fake_run_capped(cmd, **kwargs):
                captured["cmd"] = cmd
                return 0, "committed", "", False

            with patch("harness_core.agent.run_capped", side_effect=fake_run_capped):
                git_commit(Path(tmp), "S-011 Record the driving spec id", "S-011",
                          "model", "claude", ClaudeDriver(), Path(tmp) / "log.txt")

            prompt = captured["cmd"][2]
            self.assertIn("Spec: S-011", prompt)

    def test_trailer_reflects_the_given_spec_id_not_hardcoded(self):
        with tempfile.TemporaryDirectory() as tmp:
            captured = {}

            def fake_run_capped(cmd, **kwargs):
                captured["cmd"] = cmd
                return 0, "committed", "", False

            with patch("harness_core.agent.run_capped", side_effect=fake_run_capped):
                git_commit(Path(tmp), "some message", "S-042",
                          "model", "claude", ClaudeDriver(), Path(tmp) / "log.txt")

            prompt = captured["cmd"][2]
            self.assertIn("Spec: S-042", prompt)
            self.assertNotIn("Spec: S-011", prompt)

    def test_debug_mode_uses_interactive_path_not_headless(self):
        """With debug=True, git_commit calls run_attached, not run_capped."""
        with tempfile.TemporaryDirectory() as tmp:
            with patch("harness_core.agent.run_capped") as capped, \
                 patch("harness_core.agent.run_attached", return_value=0) as attached:
                git_commit(
                    Path(tmp), "S-1 Add a thing", "S-1",
                    "model", "claude", ClaudeDriver(), Path(tmp) / "log.txt",
                    debug=True, terminal="test-terminal",
                )
            capped.assert_not_called()
            attached.assert_called_once()

    def test_prompt_forbids_questions_and_requires_trailer_with_balanced_quoting(self):
        """Spec S-014: the committer must never stop to ask -- it commits."""
        with tempfile.TemporaryDirectory() as tmp:
            captured = {}

            def fake_run_capped(cmd, **kwargs):
                captured["cmd"] = cmd
                return 0, "committed", "", False

            with patch("harness_core.agent.run_capped", side_effect=fake_run_capped):
                git_commit(Path(tmp), "S-014 Make committer commit", "S-014",
                          "model", "claude", ClaudeDriver(), Path(tmp) / "log.txt")

            prompt = captured["cmd"][2]
            self.assertFalse(prompt.startswith('"'))
            self.assertIn("unattended", prompt)
            self.assertIn("Do not ask a question", prompt)
            self.assertIn("Spec: S-014", prompt)

    def test_passes_stage_commit(self):
        """Spec S-005: the git-committer's invoke_agent call is tagged with
        stage="commit" for telemetry."""
        with tempfile.TemporaryDirectory() as tmp:
            mock_invoke = MagicMock(return_value=(True, "committed"))
            with patch("harness_core.git.invoke_agent", mock_invoke):
                git_commit(Path(tmp), "some message", "S-1",
                          "model", "claude", ClaudeDriver(), Path(tmp) / "log.txt")

            self.assertEqual(mock_invoke.call_args.kwargs["stage"], "commit")


class CommitExcludesStateDirTests(unittest.TestCase):
    def _prompt(self, tmp, **kwargs):
        captured = {}

        def fake_run_capped(cmd, **kw):
            captured["cmd"] = cmd
            return 0, "committed", "", False

        with patch("harness_core.agent.run_capped", side_effect=fake_run_capped):
            git_commit(Path(tmp), "msg", "S-1", "model", "claude",
                       ClaudeDriver(), Path(tmp) / "log.txt", **kwargs)
        return captured["cmd"][2]

    def test_prompt_forbids_staging_the_harness_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompt = self._prompt(tmp)
            self.assertIn("Never stage or commit the harness state directory", prompt)
            self.assertIn("`.harness/`", prompt)
            self.assertIn("git restore --staged", prompt)

    def test_prompt_names_a_custom_state_dir_as_well(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompt = self._prompt(tmp, exclude_paths=["build/state/", ".harness"])
            self.assertIn("`.harness/`, `build/state/`", prompt)
            self.assertEqual(prompt.count("`.harness/`"), 1)


class BranchNameValidationTests(unittest.TestCase):
    def test_accepts_ordinary_branch_names(self):
        for good in ("main", "feature/search-box", "fix-42", "release/1.2.3"):
            with self.subTest(branch=good):
                self.assertIsNone(branch_name_error(good))

    def test_rejects_option_like_and_malformed_names(self):
        for bad in ("", "-b", "--force", "a..b", "a b", "x.lock", "a~1",
                    "a^", "a:b", "trailing/", "@{-1}", "HEAD"):
            with self.subTest(branch=bad):
                self.assertIsNotNone(branch_name_error(bad))

    def test_leading_dash_message_is_specific(self):
        self.assertIn("must not start with '-'", branch_name_error("-x"))

    def test_checkout_branch_refuses_invalid_name_without_touching_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            base = _init_repo(project_dir)

            err = checkout_branch(project_dir, "--orphan", base=base)

            self.assertIn("invalid branch name", err)
            self.assertEqual(current_branch(project_dir), base)
            self.assertFalse(switch_branch(project_dir, "bad..name", base=base))
            self.assertEqual(current_branch(project_dir), base)

    def test_checkout_branch_reports_git_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            _init_repo(project_dir)

            err = checkout_branch(project_dir, "feature/x", base="no-such-base")

            self.assertIsNotNone(err)
            self.assertIn("git checkout of 'feature/x' failed", err)
            self.assertNotEqual(current_branch(project_dir), "feature/x")

    def test_branch_named_like_a_file_is_still_treated_as_a_branch(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            base = _init_repo(project_dir)
            # A branch that shares its name with a tracked file must check
            # out the branch, not restore the file.
            _run(project_dir, "branch", "README.md")

            self.assertIsNone(checkout_branch(project_dir, "README.md"))
            self.assertEqual(current_branch(project_dir), "README.md")
            self.assertIsNone(checkout_branch(project_dir, base))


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


class MergeBranchTests(unittest.TestCase):
    def _feature_with_commit(self, project_dir: Path) -> str:
        """Init a repo, branch off a feature with one commit; return base name."""
        base = _init_repo(project_dir)
        _run(project_dir, "checkout", "-q", "-b", "feature/x")
        (project_dir / "feature.txt").write_text("x", encoding="utf-8")
        _run(project_dir, "add", "feature.txt")
        _run(project_dir, "commit", "-q", "-m", "add feature file")
        return base

    def test_merge_lands_the_branch_on_base_with_a_no_ff_merge_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            base = self._feature_with_commit(project_dir)

            sha = merge_branch(project_dir, base, "feature/x")

            # Returns the resulting HEAD and leaves us on the base branch.
            self.assertIsNotNone(sha)
            self.assertEqual(current_branch(project_dir), base)
            # The feature's file landed on base.
            self.assertTrue((project_dir / "feature.txt").exists())
            # --no-ff forced a real merge commit: HEAD has two parents.
            parents = _run(project_dir, "rev-list", "--parents", "-n", "1", "HEAD")
            self.assertEqual(len(parents.stdout.split()), 3)

    def test_merge_returns_none_and_leaves_tree_clean_on_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            base = _init_repo(project_dir)
            # Both branches touch the same line differently -> conflict.
            conflicted = project_dir / "README.md"
            _run(project_dir, "checkout", "-q", "-b", "feature/x")
            conflicted.write_text("feature side\n", encoding="utf-8")
            _run(project_dir, "commit", "-q", "-am", "feature edit")
            _run(project_dir, "checkout", "-q", base)
            conflicted.write_text("base side\n", encoding="utf-8")
            _run(project_dir, "commit", "-q", "-am", "base edit")

            sha = merge_branch(project_dir, base, "feature/x")

            self.assertIsNone(sha)
            # The aborted merge left no conflict markers or MERGE_HEAD behind.
            status = _run(project_dir, "status", "--porcelain").stdout.strip()
            self.assertEqual(status, "")
            self.assertFalse((project_dir / ".git" / "MERGE_HEAD").exists())


class ChangedPathsTests(unittest.TestCase):
    """`changed_paths` reports the uncommitted working-tree delta vs HEAD --
    the same view the read-only reviewers get, and the ground truth the
    structure gate diffs the `## Files` plan against."""

    def test_reports_added_modified_and_deleted_against_head(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            _init_repo(project_dir)  # commits README.md
            (project_dir / "old.txt").write_text("keep\n", encoding="utf-8")
            _run(project_dir, "add", "old.txt")
            _run(project_dir, "commit", "-q", "-m", "add old.txt")

            # Now make an uncommitted change of each kind.
            (project_dir / "README.md").write_text("changed\n", encoding="utf-8")  # M
            (project_dir / "new.txt").write_text("brand new\n", encoding="utf-8")  # A (untracked)
            (project_dir / "old.txt").unlink()  # D

            changes = changed_paths(project_dir)

            self.assertEqual(changes.get("README.md"), "M")
            self.assertEqual(changes.get("new.txt"), "A")
            self.assertEqual(changes.get("old.txt"), "D")

    def test_clean_tree_reports_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            _init_repo(project_dir)
            self.assertEqual(changed_paths(project_dir), {})


class WorkingTreeDiffTests(unittest.TestCase):
    """`working_tree_diff` combines tracked changes vs HEAD with the full
    content of untracked files, rendered as plain-text diffs (see S-008)."""

    def test_includes_a_tracked_modification_and_an_untracked_files_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            _init_repo(project_dir)  # commits README.md = "hello\n"

            (project_dir / "README.md").write_text("goodbye\n", encoding="utf-8")
            (project_dir / "new.txt").write_text("brand new content\n", encoding="utf-8")

            diff = working_tree_diff(project_dir)

            self.assertIn("README.md", diff)
            self.assertIn("-hello", diff)
            self.assertIn("+goodbye", diff)
            self.assertIn("new.txt", diff)
            self.assertIn("brand new content", diff)

    def test_clean_tree_yields_an_empty_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            _init_repo(project_dir)

            self.assertEqual(working_tree_diff(project_dir), "")

    def test_only_tracked_change_present_without_untracked_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            _init_repo(project_dir)
            (project_dir / "README.md").write_text("changed\n", encoding="utf-8")

            diff = working_tree_diff(project_dir)

            self.assertIn("README.md", diff)
            self.assertIn("+changed", diff)

    def test_only_untracked_file_present_without_tracked_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            _init_repo(project_dir)
            (project_dir / "only_new.txt").write_text("hello new\n", encoding="utf-8")

            diff = working_tree_diff(project_dir)

            self.assertIn("only_new.txt", diff)
            self.assertIn("hello new", diff)
            self.assertNotIn("README.md", diff)


class TreeFingerprintTests(unittest.TestCase):
    """`tree_fingerprint` maps every changed path to a content hash (or a
    `"deleted"` sentinel), so two snapshots can be compared as plain dicts
    (see S-008)."""

    def test_clean_tree_yields_an_empty_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            _init_repo(project_dir)

            self.assertEqual(tree_fingerprint(project_dir), {})

    def test_modified_and_new_file_get_distinct_hashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            _init_repo(project_dir)
            (project_dir / "README.md").write_text("changed\n", encoding="utf-8")
            (project_dir / "new.txt").write_text("new content\n", encoding="utf-8")

            fp = tree_fingerprint(project_dir)

            self.assertIn("README.md", fp)
            self.assertIn("new.txt", fp)
            self.assertNotEqual(fp["README.md"], fp["new.txt"])
            self.assertRegex(fp["README.md"], r"^[0-9a-f]{64}$")

    def test_deleted_file_gets_the_deleted_sentinel(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            _init_repo(project_dir)
            (project_dir / "README.md").unlink()

            fp = tree_fingerprint(project_dir)

            self.assertEqual(fp["README.md"], "deleted")

    def test_same_content_yields_the_same_hash_across_snapshots(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            _init_repo(project_dir)
            (project_dir / "new.txt").write_text("stable content\n", encoding="utf-8")

            first = tree_fingerprint(project_dir)
            second = tree_fingerprint(project_dir)

            self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
