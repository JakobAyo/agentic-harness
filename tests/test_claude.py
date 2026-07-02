"""Unit tests for `harness_core.claude.build_prompt`.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from harness_core.claude import build_prompt
from harness_core.tasks import Task


def _task() -> Task:
    return Task(id="T-000", title="dummy", verify=None, body="body",
                path=Path("/tmp/dummy.md"), content_hash="deadbeef")


class ConventionsInjectionTests(unittest.TestCase):
    def test_conventions_file_present_is_included(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            (project_dir / "CLAUDE.md").write_text(
                "Always use tabs, never spaces.", encoding="utf-8")

            prompt = build_prompt(_task(), None, project_dir=project_dir)

            self.assertIn("## Project conventions", prompt)
            self.assertIn("Always use tabs, never spaces.", prompt)

    def test_conventions_file_falls_back_to_conventions_md(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            (project_dir / "CONVENTIONS.md").write_text(
                "Prefer composition over inheritance.", encoding="utf-8")

            prompt = build_prompt(_task(), None, project_dir=project_dir)

            self.assertIn("## Project conventions", prompt)
            self.assertIn("Prefer composition over inheritance.", prompt)

    def test_no_conventions_file_omits_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)

            prompt = build_prompt(_task(), None, project_dir=project_dir)

            self.assertNotIn("## Project conventions", prompt)

    def test_no_project_dir_omits_section(self):
        prompt = build_prompt(_task(), None)

        self.assertNotIn("## Project conventions", prompt)

    def test_conventions_are_truncated_to_char_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            (project_dir / "CLAUDE.md").write_text("x" * 1000, encoding="utf-8")

            prompt = build_prompt(_task(), None, project_dir=project_dir,
                                  max_conventions_chars=50)

            self.assertIn("x" * 50, prompt)
            self.assertNotIn("x" * 51, prompt)

    def test_task_body_and_rules_still_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            (project_dir / "CLAUDE.md").write_text("Some convention.", encoding="utf-8")

            prompt = build_prompt(_task(), None, project_dir=project_dir)

            self.assertIn("body", prompt)
            self.assertIn("## Rules", prompt)


if __name__ == "__main__":
    unittest.main()
