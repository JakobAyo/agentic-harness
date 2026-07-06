"""Unit tests for `harness_core.specs`: frontmatter `type` parsing and the
type -> review-weight mapping.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from harness_core.specs import load_specs, review_required


def _write_spec(
    dir_path: Path,
    name: str,
    type_line: str | None,
    branch_line: str | None = None,
    spec_id: str = "S-000",
) -> None:
    fm = ["---", f"id: {spec_id}", "title: A spec"]
    if type_line is not None:
        fm.append(f"type: {type_line}")
    if branch_line is not None:
        fm.append(f"branch: {branch_line}")
    fm.append("---")
    (dir_path / name).write_text("\n".join(fm) + "\n\nBody.\n", encoding="utf-8")


class LoadSpecsTypeTests(unittest.TestCase):
    def test_parses_each_valid_type(self):
        for t in ("feat", "fix", "chore", "debug"):
            with tempfile.TemporaryDirectory() as d:
                dir_path = Path(d)
                _write_spec(dir_path, "001-spec.md", t)
                spec = load_specs(dir_path)[0]
                self.assertEqual(spec.type, t)

    def test_absent_type_is_none(self):
        with tempfile.TemporaryDirectory() as d:
            dir_path = Path(d)
            _write_spec(dir_path, "001-spec.md", None)
            spec = load_specs(dir_path)[0]
            self.assertIsNone(spec.type)

    def test_unrecognised_type_is_none(self):
        with tempfile.TemporaryDirectory() as d:
            dir_path = Path(d)
            _write_spec(dir_path, "001-spec.md", "urgent")
            spec = load_specs(dir_path)[0]
            self.assertIsNone(spec.type)


class LoadSpecsBranchTests(unittest.TestCase):
    def test_branch_set(self):
        with tempfile.TemporaryDirectory() as d:
            dir_path = Path(d)
            _write_spec(dir_path, "001-spec.md", "feat", branch_line="feature/search-box")
            spec = load_specs(dir_path)[0]
            self.assertEqual(spec.branch, "feature/search-box")

    def test_absent_branch_is_none(self):
        with tempfile.TemporaryDirectory() as d:
            dir_path = Path(d)
            _write_spec(dir_path, "001-spec.md", "feat")
            spec = load_specs(dir_path)[0]
            self.assertIsNone(spec.branch)

    def test_empty_branch_is_none(self):
        with tempfile.TemporaryDirectory() as d:
            dir_path = Path(d)
            _write_spec(dir_path, "001-spec.md", "feat", branch_line='""')
            spec = load_specs(dir_path)[0]
            self.assertIsNone(spec.branch)

    def test_whitespace_branch_is_none(self):
        with tempfile.TemporaryDirectory() as d:
            dir_path = Path(d)
            _write_spec(dir_path, "001-spec.md", "feat", branch_line='"   "')
            spec = load_specs(dir_path)[0]
            self.assertIsNone(spec.branch)

    def test_consecutive_specs_share_branch(self):
        with tempfile.TemporaryDirectory() as d:
            dir_path = Path(d)
            _write_spec(
                dir_path, "001-spec.md", "feat",
                branch_line="feature/search-box", spec_id="S-001",
            )
            _write_spec(
                dir_path, "002-spec.md", "feat",
                branch_line="feature/search-box", spec_id="S-002",
            )
            specs = load_specs(dir_path)
            self.assertEqual(specs[0].branch, "feature/search-box")
            self.assertEqual(specs[1].branch, "feature/search-box")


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
