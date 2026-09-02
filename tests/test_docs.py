"""Unit tests for `harness_core.docs` (feature-completion README/CHANGELOG
updates -- see spec S-004).

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness_core.docs import update_changelog, update_readme_best_effort
from harness_core.driver import ClaudeDriver
from harness_core.specs import Spec


def _spec(tid: str, title: str) -> Spec:
    return Spec(id=tid, title=title, verify=None, body="",
                path=Path(f"/tmp/{tid}.md"), content_hash="h", branch="feature/x")


_EXISTING_CHANGELOG = """# Changelog

All notable changes to this project are documented here.

## [0.3.1] - 2026-07-02

### Changed
- Something.

## [0.3.0] - 2026-07-02

### Added
- Something else.
"""

_UNRELEASED_NO_ADDED_CHANGELOG = """# Changelog

All notable changes to this project are documented here.

## [Unreleased]

### Fixed
- Something fixed.

## [0.3.0] - 2026-07-02

### Added
- Something else.
"""


class UpdateChangelogTests(unittest.TestCase):
    def test_creates_unreleased_section_above_latest_dated_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            (project_dir / "CHANGELOG.md").write_text(_EXISTING_CHANGELOG, encoding="utf-8")

            update_changelog(project_dir, [_spec("S-1", "Add a thing")])

            text = (project_dir / "CHANGELOG.md").read_text(encoding="utf-8")
            unreleased_idx = text.index("## [Unreleased]")
            latest_idx = text.index("## [0.3.1]")
            self.assertLess(unreleased_idx, latest_idx)
            self.assertIn("### Added", text)
            self.assertIn("- S-1: Add a thing", text)

    def test_appends_bullets_for_every_spec_in_the_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            (project_dir / "CHANGELOG.md").write_text(_EXISTING_CHANGELOG, encoding="utf-8")

            update_changelog(project_dir, [
                _spec("S-1", "Add a thing"),
                _spec("S-2", "Add another thing"),
            ])

            text = (project_dir / "CHANGELOG.md").read_text(encoding="utf-8")
            self.assertIn("- S-1: Add a thing", text)
            self.assertIn("- S-2: Add another thing", text)

    def test_second_group_reuses_the_existing_unreleased_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            (project_dir / "CHANGELOG.md").write_text(_EXISTING_CHANGELOG, encoding="utf-8")

            update_changelog(project_dir, [_spec("S-1", "First feature")])
            update_changelog(project_dir, [_spec("S-2", "Second feature")])

            text = (project_dir / "CHANGELOG.md").read_text(encoding="utf-8")
            self.assertEqual(text.count("## [Unreleased]"), 1)
            self.assertIn("- S-1: First feature", text)
            self.assertIn("- S-2: Second feature", text)

    def test_creates_added_subsection_when_unreleased_has_no_added_yet(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            (project_dir / "CHANGELOG.md").write_text(
                _UNRELEASED_NO_ADDED_CHANGELOG, encoding="utf-8")

            update_changelog(project_dir, [_spec("S-1", "Add a thing")])

            text = (project_dir / "CHANGELOG.md").read_text(encoding="utf-8")
            self.assertEqual(text.count("## [Unreleased]"), 1)
            self.assertIn("### Fixed", text)
            self.assertIn("### Added", text)
            self.assertIn("- S-1: Add a thing", text)

            unreleased_idx = text.index("## [Unreleased]")
            next_version_idx = text.index("## [0.3.0]")
            added_idx = text.index("### Added")
            bullet_idx = text.index("- S-1: Add a thing")
            self.assertTrue(unreleased_idx < added_idx < next_version_idx)
            self.assertTrue(unreleased_idx < bullet_idx < next_version_idx)

    def test_missing_changelog_is_left_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)

            update_changelog(project_dir, [_spec("S-1", "Add a thing")])

            self.assertFalse((project_dir / "CHANGELOG.md").exists())


class UpdateReadmeBestEffortTests(unittest.TestCase):
    def test_delegates_to_the_coding_agent_exactly_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            with patch("harness_core.docs.invoke_agent", return_value=(True, "")) as mock_invoke:
                update_readme_best_effort(
                    project_dir, [_spec("S-1", "Add a thing")],
                    "coding-model", "claude", ClaudeDriver(),
                    Path(tmp) / "readme.log", 60,
                )

            mock_invoke.assert_called_once()
            prompt = mock_invoke.call_args[0][0]
            self.assertIn("S-1: Add a thing", prompt)
            self.assertIn("README.md", prompt)
            self.assertEqual(mock_invoke.call_args.kwargs["stage"], "readme")

    def test_a_claude_error_is_not_raised_as_a_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            with patch("harness_core.docs.invoke_agent", return_value=(False, "boom")):
                update_readme_best_effort(
                    project_dir, [_spec("S-1", "Add a thing")],
                    "coding-model", "claude", ClaudeDriver(),
                    Path(tmp) / "readme.log", 60,
                )
            # No exception -- best-effort means a bad outcome is swallowed.

    def test_debug_mode_uses_interactive_path_not_headless(self):
        """With debug=True, the README updater calls run_attached, not run_capped."""
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            with patch("harness_core.agent.run_capped") as capped, \
                 patch("harness_core.agent.run_attached", return_value=0) as attached:
                update_readme_best_effort(
                    project_dir, [_spec("S-1", "Add a thing")],
                    "coding-model", "claude", ClaudeDriver(),
                    Path(tmp) / "readme.log", 60,
                    debug=True, terminal="test-terminal",
                )
            capped.assert_not_called()
            attached.assert_called_once()


if __name__ == "__main__":
    unittest.main()
