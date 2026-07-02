"""Unit tests for `harness_core.tasks`: frontmatter `type` parsing and the
type -> review-weight mapping.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from harness_core.tasks import load_tasks, review_required


def _write_spec(dir_path: Path, name: str, type_line: str | None) -> None:
    fm = ["---", "id: T-000", "title: A task"]
    if type_line is not None:
        fm.append(f"type: {type_line}")
    fm.append("---")
    (dir_path / name).write_text("\n".join(fm) + "\n\nBody.\n", encoding="utf-8")


class LoadTasksTypeTests(unittest.TestCase):
    def test_parses_each_valid_type(self):
        for t in ("feat", "fix", "chore", "debug"):
            with tempfile.TemporaryDirectory() as d:
                dir_path = Path(d)
                _write_spec(dir_path, "001-task.md", t)
                task = load_tasks(dir_path)[0]
                self.assertEqual(task.type, t)

    def test_absent_type_is_none(self):
        with tempfile.TemporaryDirectory() as d:
            dir_path = Path(d)
            _write_spec(dir_path, "001-task.md", None)
            task = load_tasks(dir_path)[0]
            self.assertIsNone(task.type)

    def test_unrecognised_type_is_none(self):
        with tempfile.TemporaryDirectory() as d:
            dir_path = Path(d)
            _write_spec(dir_path, "001-task.md", "urgent")
            task = load_tasks(dir_path)[0]
            self.assertIsNone(task.type)


class ReviewRequiredTests(unittest.TestCase):
    def test_chore_skips_review(self):
        self.assertFalse(review_required("chore"))

    def test_feat_fix_debug_run_review(self):
        for t in ("feat", "fix", "debug"):
            self.assertTrue(review_required(t))

    def test_absent_type_defaults_to_review(self):
        self.assertTrue(review_required(None))

    def test_unrecognised_type_defaults_to_review(self):
        self.assertTrue(review_required("urgent"))


if __name__ == "__main__":
    unittest.main()
