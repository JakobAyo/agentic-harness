"""Unit tests for the create-specs Files-section linter.

The linter ships as a standalone script under the skill's ``scripts/`` dir, so
it is loaded by path rather than imported as a package module.

Run with:  python -m pytest
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

_SCRIPT = (
    Path(__file__).resolve().parent.parent
    / ".claude" / "skills" / "create-specs" / "scripts" / "check_specs_files.py"
)
_spec = importlib.util.spec_from_file_location("check_specs_files", _SCRIPT)
lint = importlib.util.module_from_spec(_spec)
# Register before exec so decorators like @dataclass can resolve the module.
sys.modules[_spec.name] = lint
_spec.loader.exec_module(lint)


class ParseTreeTests(unittest.TestCase):
    def test_read_marker_is_context_and_keeps_its_citation(self):
        block = (
            "lib/\n"
            "└── resolve-owner.ts   -- READ    resolveOwner(); from S-023\n"
        )
        entries = {e.path: e for e in lint.parse_tree(block, 1)}
        entry = entries["lib/resolve-owner.ts"]
        self.assertIsNone(entry.tag)  # READ is context, not a tree-mutating op
        self.assertEqual(entry.cited, ["S-023"])  # citation survives for checking

    def test_hash_comment_is_still_stripped_and_cited(self):
        block = "lib/\n└── client.ts   # from S-015B — Prisma client\n"
        entry = {e.path: e for e in lint.parse_tree(block, 1)}["lib/client.ts"]
        self.assertIsNone(entry.tag)
        self.assertIsNone(entry.marker)  # a bare `#` comment is NOT a marker
        self.assertEqual(entry.cited, ["S-015B"])

    def test_unrecognised_marker_is_captured_as_bad(self):
        block = "lib/\n└── a.ts   -- UPDATE  typo for MODIFY\n"
        entry = {e.path: e for e in lint.parse_tree(block, 1)}["lib/a.ts"]
        self.assertIsNone(entry.tag)
        self.assertIsNone(entry.marker)
        self.assertEqual(entry.bad_marker, "UPDATE")

    def test_double_dash_inside_a_comment_is_not_a_marker(self):
        block = "lib/\n└── a.ts   -- READ  see bar -- baz\n"
        entry = {e.path: e for e in lint.parse_tree(block, 1)}["lib/a.ts"]
        self.assertEqual(entry.marker, "READ")  # the READ marker, not "baz"
        self.assertIsNone(entry.bad_marker)


class ReplayTests(unittest.TestCase):
    """End-to-end: write two specs to a temp dir and run the linter's main()."""

    def _run(self, files: dict[str, str]) -> int:
        with tempfile.TemporaryDirectory() as d:
            for name, text in files.items():
                (Path(d) / name).write_text(text, encoding="utf-8")
            return lint.main(["--specs", d, "--from-scratch"])

    def _spec(self, sid: str, tree: str) -> str:
        return f"---\nid: {sid}\n---\n\n## Files\n\n```text\n{tree}\n```\n"

    def test_read_of_a_file_an_earlier_spec_adds_is_ok(self):
        rc = self._run({
            "001-a.md": self._spec("S-001", "lib/\n└── dep.ts   -- ADD   new helper\n"),
            "002-b.md": self._spec("S-002", "lib/\n└── dep.ts   -- READ  from S-001\n"),
        })
        self.assertEqual(rc, 0)  # no errors: dep.ts exists by the time S-002 reads it

    def test_read_citing_a_spec_that_never_produces_the_file_errors(self):
        rc = self._run({
            "001-a.md": self._spec("S-001", "lib/\n└── other.ts   -- ADD   unrelated\n"),
            "002-b.md": self._spec("S-002", "lib/\n└── dep.ts     -- READ  from S-001\n"),
        })
        self.assertEqual(rc, 1)  # S-001's Files section never produces dep.ts


class StrictTagTests(unittest.TestCase):
    """A file entry with no tag (bare `#` or nothing) or a bad tag is an error;
    directory/parent nodes are exempt."""

    def _findings(self, tree: str):
        spec = f"---\nid: S-001\n---\n\n## Files\n\n```text\n{tree}\n```\n"
        block, base = lint.extract_files_block(spec)
        specs = [lint.Spec(file="001.md", sid="S-001", has_files=True,
                           entries=lint.parse_tree(block, base))]
        rep = lint.Replayer(specs, "lenient", None)
        rep.run()
        return [f for f in rep.findings if f.level == "error"]

    def test_untagged_file_is_an_error(self):
        errs = self._findings("lib/\n└── route.ts   # from S-025 — reference only\n")
        self.assertTrue(any("has no tag" in f.msg for f in errs))

    def test_file_with_no_annotation_at_all_is_an_error(self):
        errs = self._findings("lib/\n└── loose.ts\n")
        self.assertTrue(any("has no tag" in f.msg for f in errs))

    def test_unrecognised_tag_is_an_error(self):
        errs = self._findings("lib/\n└── a.ts   -- UPDATE  oops\n")
        self.assertTrue(any("unrecognised tag" in f.msg for f in errs))

    def test_directory_without_a_tag_is_fine(self):
        errs = self._findings("lib/\n└── ui/   # shadcn primitives, reused\n")
        self.assertEqual(errs, [])

    def test_read_and_change_tags_are_fine(self):
        errs = self._findings(
            "lib/\n├── a.ts   -- MODIFY  edit\n└── dep.ts  -- READ  imported\n")
        self.assertEqual(errs, [])


if __name__ == "__main__":
    unittest.main()
