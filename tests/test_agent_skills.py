"""Tests for bundled agent skills.

Verifies that the documented output formats in shipped skill files are
compatible with the harness's own parsers — keeping the docs and the
parsers from drifting apart.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from harness_core.review import parse_findings

_SKILLS_DIR = (
    Path(__file__).parent.parent / "harness_core" / "agent_skills"
)


class TestAcceptanceReviewSkill(unittest.TestCase):
    """The acceptance-review SKILL.md example FINDING: line must parse."""

    def _skill_text(self) -> str:
        path = _SKILLS_DIR / "acceptance-review" / "SKILL.md"
        return path.read_text(encoding="utf-8")

    def test_example_finding_line_parses(self):
        """Extract the worked-example FINDING: line from SKILL.md and assert
        the harness parser returns exactly one finding for it."""
        text = self._skill_text()
        # Find the worked example: a FINDING: line with a numeric AC id
        # (not the format template lines that use AC-N as a placeholder).
        finding_lines = [
            line.strip()
            for line in text.splitlines()
            if re.match(r"FINDING\s*:\s*AC[\s\-]?\d+\b", line.strip(), re.IGNORECASE)
        ]
        self.assertTrue(
            finding_lines,
            "No worked-example FINDING: line (with numeric AC id) found in "
            "acceptance-review SKILL.md",
        )
        example_line = finding_lines[0]
        findings = parse_findings(example_line)
        self.assertEqual(
            len(findings), 1,
            f"Expected parse_findings to return 1 finding for:\n  {example_line!r}\n"
            f"Got: {findings!r}",
        )
        finding = findings[0]
        self.assertFalse(
            finding.met,
            f"Example FINDING: line should be UNMET, got met={finding.met!r}",
        )
        self.assertTrue(
            finding.criterion_id.startswith("AC-"),
            f"Expected criterion_id like AC-N, got {finding.criterion_id!r}",
        )

    def test_skill_version_above_1_0_0(self):
        """The skill's declared version must be higher than 1.0.0."""
        text = self._skill_text()
        m = re.search(r"version:\s*(\S+)", text)
        self.assertIsNotNone(m, "No version field found in SKILL.md frontmatter")
        version_str = m.group(1)
        parts = [int(x) for x in version_str.split(".")]
        self.assertGreater(
            parts,
            [1, 0, 0],
            f"Skill version {version_str!r} must be > 1.0.0",
        )


if __name__ == "__main__":
    unittest.main()
