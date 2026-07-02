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
    def test_project_claude_md_is_not_injected(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            (project_dir / "CLAUDE.md").write_text(
                "Always use tabs, never spaces.", encoding="utf-8")

            prompt = build_prompt(_task(), None)

            self.assertNotIn("## Project conventions", prompt)
            self.assertNotIn("Always use tabs, never spaces.", prompt)

    def test_task_body_and_rules_still_present(self):
        prompt = build_prompt(_task(), None)

        self.assertIn("body", prompt)
        self.assertIn("## Rules", prompt)


class FailureHistoryTests(unittest.TestCase):
    def test_first_attempt_has_no_history_section(self):
        prompt = build_prompt(_task(), None)

        self.assertNotIn("previous attempt", prompt)

    def test_history_references_every_prior_attempt(self):
        history = [
            {"attempt": 1, "report": "$ pytest\nAssertionError: attempt one failed here"},
            {"attempt": 2, "report": "$ pytest\nAssertionError: attempt two failed here"},
        ]

        prompt = build_prompt(_task(), history)

        self.assertIn("Attempt 1", prompt)
        self.assertIn("Attempt 2", prompt)
        self.assertIn("attempt one failed here", prompt)
        self.assertIn("attempt two failed here", prompt)

    def test_latest_attempt_shown_in_full_older_ones_condensed(self):
        history = [
            {"attempt": 1, "report": "x" * 5000},
            {"attempt": 2, "report": "y" * 5000},
        ]

        prompt = build_prompt(_task(), history, max_failure_chars=1000)

        self.assertIn("### Attempt 2 (most recent)", prompt)
        self.assertIn("y" * 500, prompt)
        self.assertNotIn("x" * 500, prompt)

    def test_total_history_stays_within_char_budget(self):
        history = [{"attempt": n, "report": "z" * 5000} for n in range(1, 5)]

        prompt = build_prompt(_task(), history, max_failure_chars=1000)

        history_section = prompt.split("## Your previous attempts did NOT pass", 1)[1]
        self.assertLess(len(history_section), 1500)


if __name__ == "__main__":
    unittest.main()
