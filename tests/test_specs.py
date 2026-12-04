"""Unit tests for `harness_core.specs`: frontmatter `type` parsing and the
type -> review-weight mapping.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from harness_core.specs import load_specs, review_required, select_sections, split_sections


def _write_spec(
    dir_path: Path,
    name: str,
    type_line: str | None,
    branch_line: str | None = None,
    spec_id: str = "S-000",
    review_panel_line: str | None = None,
) -> None:
    fm = ["---", f"id: {spec_id}", "title: A spec"]
    if type_line is not None:
        fm.append(f"type: {type_line}")
    if branch_line is not None:
        fm.append(f"branch: {branch_line}")
    if review_panel_line is not None:
        fm.append(f"review_panel: {review_panel_line}")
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


class LoadSpecsInvalidBranchTests(unittest.TestCase):
    def test_rejects_unsafe_branch_names(self):
        for bad in ("-evil", "--upload-pack=x", "feature..x", "has space",
                    "ends.lock", "bad~name", "feature/", "@{-1}"):
            with self.subTest(branch=bad), tempfile.TemporaryDirectory() as d:
                dir_path = Path(d)
                _write_spec(dir_path, "001-spec.md", "feat",
                            branch_line=f'"{bad}"')
                with self.assertRaises(ValueError) as cm:
                    load_specs(dir_path)
                msg = str(cm.exception)
                self.assertIn("invalid branch name", msg)
                self.assertIn("001-spec.md", msg)


class LoadSpecsIdValidationTests(unittest.TestCase):
    def test_accepts_safe_ids(self):
        for good in ("S-001", "fix_42", "v1.2.3", "abc"):
            with self.subTest(id=good), tempfile.TemporaryDirectory() as d:
                dir_path = Path(d)
                _write_spec(dir_path, "001-spec.md", "feat", spec_id=good)
                self.assertEqual(load_specs(dir_path)[0].id, good)

    def test_rejects_ids_that_are_unsafe_path_components(self):
        for bad in ("..", ".", "../escape", "a/b", "a\\b", "has space",
                    "/abs", "s\u00e9"):
            with self.subTest(id=bad), tempfile.TemporaryDirectory() as d:
                dir_path = Path(d)
                _write_spec(dir_path, "001-spec.md", "feat", spec_id=f'"{bad}"')
                with self.assertRaises(ValueError) as cm:
                    load_specs(dir_path)
                msg = str(cm.exception)
                self.assertIn("invalid spec id", msg)
                self.assertIn("001-spec.md", msg)

    def test_filename_stem_fallback_is_validated_too(self):
        with tempfile.TemporaryDirectory() as d:
            dir_path = Path(d)
            (dir_path / "bad name.md").write_text(
                "---\ntitle: no id\n---\n\nBody.\n", encoding="utf-8")
            with self.assertRaises(ValueError) as cm:
                load_specs(dir_path)
            self.assertIn("invalid spec id 'bad name'", str(cm.exception))


class LoadSpecsReviewPanelTests(unittest.TestCase):
    def test_review_panel_set(self):
        with tempfile.TemporaryDirectory() as d:
            dir_path = Path(d)
            _write_spec(dir_path, "001-spec.md", "feat", review_panel_line="3")
            spec = load_specs(dir_path)[0]
            self.assertEqual(spec.review_panel, 3)

    def test_absent_review_panel_is_none(self):
        with tempfile.TemporaryDirectory() as d:
            dir_path = Path(d)
            _write_spec(dir_path, "001-spec.md", "feat")
            spec = load_specs(dir_path)[0]
            self.assertIsNone(spec.review_panel)

    def test_non_integer_review_panel_is_none(self):
        with tempfile.TemporaryDirectory() as d:
            dir_path = Path(d)
            _write_spec(dir_path, "001-spec.md", "feat", review_panel_line="lots")
            spec = load_specs(dir_path)[0]
            self.assertIsNone(spec.review_panel)

    def test_empty_review_panel_is_none(self):
        with tempfile.TemporaryDirectory() as d:
            dir_path = Path(d)
            _write_spec(dir_path, "001-spec.md", "feat", review_panel_line='""')
            spec = load_specs(dir_path)[0]
            self.assertIsNone(spec.review_panel)

    def test_below_one_review_panel_clamps_to_one(self):
        with tempfile.TemporaryDirectory() as d:
            dir_path = Path(d)
            _write_spec(dir_path, "001-spec.md", "feat", review_panel_line="0")
            spec = load_specs(dir_path)[0]
            self.assertEqual(spec.review_panel, 1)

            _write_spec(dir_path, "002-spec.md", "feat", review_panel_line="-5",
                       spec_id="S-002")
            spec2 = load_specs(dir_path)[1]
            self.assertEqual(spec2.review_panel, 1)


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


_FULL_BODY = """\
## Goal (functional)

GOAL_MARKER text.

## Acceptance Criteria (functional)

- [ ] AC_MARKER one.
- [ ] AC_MARKER two.

## Out of Scope

- OOS_MARKER.

## Files (technical — enforced by the structure gate)

```text
src/
└── a.ts        -- MODIFY   FILES_MARKER
```

## Implementation Notes (technical — advisory)

IMPL_MARKER details.
"""


class SplitSectionsTests(unittest.TestCase):
    def test_splits_every_heading_variant_used_by_specs(self):
        sections = split_sections(_FULL_BODY)
        self.assertEqual(
            set(sections.keys()),
            {"goal", "acceptance criteria", "out of scope", "files",
             "implementation notes"},
        )

    def test_each_section_holds_only_its_own_text(self):
        sections = split_sections(_FULL_BODY)
        self.assertIn("GOAL_MARKER", sections["goal"])
        self.assertNotIn("AC_MARKER", sections["goal"])

        self.assertIn("AC_MARKER", sections["acceptance criteria"])
        self.assertNotIn("OOS_MARKER", sections["acceptance criteria"])

        self.assertIn("OOS_MARKER", sections["out of scope"])
        self.assertNotIn("FILES_MARKER", sections["out of scope"])

        self.assertIn("FILES_MARKER", sections["files"])
        self.assertNotIn("IMPL_MARKER", sections["files"])

        self.assertIn("IMPL_MARKER", sections["implementation notes"])

    def test_case_insensitive_and_parenthetical_suffix_is_stripped(self):
        body = "## GOAL (Functional)\n\nGOAL_MARKER.\n"
        sections = split_sections(body)
        self.assertIn("goal", sections)
        self.assertIn("GOAL_MARKER", sections["goal"])

    def test_old_advisory_files_heading_normalizes_the_same_as_enforced(self):
        body = "## Files (technical — advisory)\n\nFILES_MARKER.\n"
        sections = split_sections(body)
        self.assertIn("files", sections)
        self.assertIn("FILES_MARKER", sections["files"])

    def test_heading_with_nothing_under_it_is_dropped(self):
        body = "## Out of Scope\n\n## Files (technical — advisory)\n\nsomething\n"
        sections = split_sections(body)
        self.assertNotIn("out of scope", sections)
        self.assertIn("files", sections)

    def test_body_without_any_heading_yields_no_sections(self):
        self.assertEqual(split_sections("just prose, no headings at all\n"), {})


class SelectSectionsTests(unittest.TestCase):
    def test_reassembles_wanted_sections_in_order(self):
        sections = split_sections(_FULL_BODY)
        result = select_sections(sections, ["goal", "acceptance criteria"])
        self.assertIn("GOAL_MARKER", result)
        self.assertIn("AC_MARKER", result)
        self.assertNotIn("FILES_MARKER", result)
        self.assertLess(result.index("GOAL_MARKER"), result.index("AC_MARKER"))

    def test_missing_required_name_falls_back_to_none(self):
        sections = split_sections("## Goal\n\nGOAL_MARKER.\n")
        result = select_sections(sections, ["goal", "acceptance criteria"],
                                  required={"acceptance criteria"})
        self.assertIsNone(result)

    def test_missing_optional_name_is_simply_omitted(self):
        sections = split_sections("## Acceptance Criteria\n\nAC_MARKER.\n")
        result = select_sections(sections, ["goal", "acceptance criteria"],
                                  required={"acceptance criteria"})
        self.assertIn("AC_MARKER", result)
        self.assertNotIn("GOAL_MARKER", result)

    def test_nothing_selected_at_all_falls_back_to_none(self):
        sections = split_sections(_FULL_BODY)
        result = select_sections(sections, ["nonexistent"])
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
