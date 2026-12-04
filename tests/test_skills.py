"""Unit tests for `harness_core.skills` -- keeping harness-written files
(delivered skills, the `.harness/` state dir) out of the target repo via
`.git/info/exclude`.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from harness_core.skills import exclude_state_dir, sync_agent_skills


def _git_init(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)


class ExcludeStateDirTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.project = self.tmp / "project"
        _git_init(self.project)
        self.exclude = self.project / ".git" / "info" / "exclude"

    def _lines(self) -> list[str]:
        return self.exclude.read_text(encoding="utf-8").splitlines()

    def test_default_state_dir_is_excluded(self):
        pattern = exclude_state_dir(self.project, self.project / ".harness")

        self.assertEqual(pattern, "/.harness/")
        self.assertIn("/.harness/", self._lines())

    def test_excluded_state_dir_is_ignored_by_git(self):
        exclude_state_dir(self.project, self.project / ".harness")
        (self.project / ".harness" / "logs").mkdir(parents=True)
        (self.project / ".harness" / "logs" / "prompt.log").write_text("secret prompt")

        status = subprocess.run(["git", "status", "--porcelain"], cwd=self.project,
                                capture_output=True, text=True, check=True).stdout
        self.assertEqual(status.strip(), "")

    def test_is_idempotent(self):
        exclude_state_dir(self.project, self.project / ".harness")
        exclude_state_dir(self.project, self.project / ".harness")

        self.assertEqual(self._lines().count("/.harness/"), 1)

    def test_existing_equivalent_line_is_not_duplicated(self):
        self.exclude.write_text("# comment\n.harness/\n", encoding="utf-8")

        exclude_state_dir(self.project, self.project / ".harness")

        self.assertEqual(self._lines(), ["# comment", ".harness/"])

    def test_preserves_existing_content_without_trailing_newline(self):
        self.exclude.write_text("*.tmp", encoding="utf-8")

        exclude_state_dir(self.project, self.project / ".harness")

        self.assertEqual(self._lines(), ["*.tmp", "/.harness/"])

    def test_missing_info_dir_is_created(self):
        shutil.rmtree(self.project / ".git" / "info", ignore_errors=True)

        exclude_state_dir(self.project, self.project / ".harness")

        self.assertEqual(self._lines(), ["/.harness/"])

    def test_custom_state_dir_inside_project_uses_its_relative_path(self):
        pattern = exclude_state_dir(self.project, self.project / "build" / "harness-state")

        self.assertEqual(pattern, "/build/harness-state/")
        self.assertIn("/build/harness-state/", self._lines())

    def test_state_dir_outside_project_is_left_alone(self):
        before = self.exclude.read_text(encoding="utf-8") if self.exclude.is_file() else None

        self.assertIsNone(exclude_state_dir(self.project, self.tmp / "elsewhere"))

        after = self.exclude.read_text(encoding="utf-8") if self.exclude.is_file() else None
        self.assertEqual(before, after)

    def test_state_dir_equal_to_project_is_never_excluded(self):
        self.assertIsNone(exclude_state_dir(self.project, self.project))

    def test_project_nested_in_a_larger_repo_is_anchored_at_the_repo_root(self):
        sub = self.project / "services" / "api"
        sub.mkdir(parents=True)

        pattern = exclude_state_dir(sub, sub / ".harness")

        self.assertEqual(pattern, "/services/api/.harness/")
        self.assertIn("/services/api/.harness/", self._lines())

    def test_not_a_git_repo_is_a_no_op(self):
        plain = self.tmp / "plain"
        plain.mkdir()

        self.assertIsNone(exclude_state_dir(plain, plain / ".harness"))
        self.assertFalse((plain / ".git").exists())


class SyncAgentSkillsExcludeTests(unittest.TestCase):
    def test_missing_info_dir_is_created_and_skills_excluded_once(self):
        with tempfile.TemporaryDirectory() as d:
            project = Path(d) / "project"
            _git_init(project)
            shutil.rmtree(project / ".git" / "info", ignore_errors=True)

            synced = sync_agent_skills(project)
            sync_agent_skills(project)

            if not synced:
                self.skipTest("no bundled skills")
            lines = (project / ".git" / "info" / "exclude").read_text().splitlines()
            for name in synced:
                self.assertEqual(lines.count(f".claude/skills/{name}/"), 1)


if __name__ == "__main__":
    unittest.main()
