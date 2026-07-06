"""Unit tests for `harness_core.agent.build_prompt` and `invoke_agent`.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness_core.agent import build_prompt, invoke_agent
from harness_core.driver import ClaudeDriver
from harness_core.specs import Spec


def _spec() -> Spec:
    return Spec(id="S-000", title="dummy", verify=None, body="body",
                path=Path("/tmp/dummy.md"), content_hash="deadbeef")


class ConventionsInjectionTests(unittest.TestCase):
    def test_project_claude_md_is_not_injected(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            (project_dir / "CLAUDE.md").write_text(
                "Always use tabs, never spaces.", encoding="utf-8")

            prompt = build_prompt(_spec(), None)

            self.assertNotIn("## Project conventions", prompt)
            self.assertNotIn("Always use tabs, never spaces.", prompt)

    def test_spec_body_and_rules_still_present(self):
        prompt = build_prompt(_spec(), None)

        self.assertIn("body", prompt)
        self.assertIn("## Rules", prompt)


class FailureHistoryTests(unittest.TestCase):
    def test_first_attempt_has_no_history_section(self):
        prompt = build_prompt(_spec(), None)

        self.assertNotIn("previous attempt", prompt)

    def test_history_references_every_prior_attempt(self):
        history = [
            {"attempt": 1, "report": "$ pytest\nAssertionError: attempt one failed here"},
            {"attempt": 2, "report": "$ pytest\nAssertionError: attempt two failed here"},
        ]

        prompt = build_prompt(_spec(), history)

        self.assertIn("Attempt 1", prompt)
        self.assertIn("Attempt 2", prompt)
        self.assertIn("attempt one failed here", prompt)
        self.assertIn("attempt two failed here", prompt)

    def test_latest_attempt_shown_in_full_older_ones_condensed(self):
        history = [
            {"attempt": 1, "report": "x" * 5000},
            {"attempt": 2, "report": "y" * 5000},
        ]

        prompt = build_prompt(_spec(), history, max_failure_chars=1000)

        self.assertIn("### Attempt 2 (most recent)", prompt)
        self.assertIn("y" * 500, prompt)
        self.assertNotIn("x" * 500, prompt)

    def test_total_history_stays_within_char_budget(self):
        history = [{"attempt": n, "report": "z" * 5000} for n in range(1, 5)]

        prompt = build_prompt(_spec(), history, max_failure_chars=1000)

        history_section = prompt.split("## Your previous attempts did NOT pass", 1)[1]
        self.assertLess(len(history_section), 1500)


_COMPOSITION_RE = re.compile(
    r"\[composition\] total≈(\d+) chars, failure-history≈(\d+) chars")


def _fake_run_capped(cmd, **kwargs):
    return 0, json.dumps({"result": "ok"}), "", False


class CompositionLoggingTests(unittest.TestCase):
    def test_first_attempt_reports_zero_history_chars(self):
        prompt = build_prompt(_spec(), None)
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "attempt-1.claude.log"
            with patch("harness_core.agent.run_capped", side_effect=_fake_run_capped):
                invoke_agent(prompt, Path(tmp), "claude-opus-4-8", access="write",
                            bin="claude", driver=ClaudeDriver(), log_path=log_path,
                            log_composition=True)

            log_text = log_path.read_text(encoding="utf-8")
            match = _COMPOSITION_RE.search(log_text)
            self.assertIsNotNone(match)
            total_chars, history_chars = int(match.group(1)), int(match.group(2))
            self.assertEqual(total_chars, len(prompt))
            self.assertEqual(history_chars, 0)
            self.assertIn("=== PROMPT ===", log_text)
            self.assertIn(prompt, log_text)

    def test_retry_reports_nonzero_history_chars(self):
        history = [{"attempt": 1, "report": "AssertionError: boom"}]
        prompt = build_prompt(_spec(), history)
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "attempt-2.claude.log"
            with patch("harness_core.agent.run_capped", side_effect=_fake_run_capped):
                invoke_agent(prompt, Path(tmp), "claude-opus-4-8", access="write",
                            bin="claude", driver=ClaudeDriver(), log_path=log_path,
                            log_composition=True)

            log_text = log_path.read_text(encoding="utf-8")
            match = _COMPOSITION_RE.search(log_text)
            self.assertIsNotNone(match)
            total_chars, history_chars = int(match.group(1)), int(match.group(2))
            self.assertEqual(total_chars, len(prompt))
            self.assertGreater(history_chars, 0)

    def test_composition_not_logged_when_disabled(self):
        prompt = build_prompt(_spec(), None)
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "review.log"
            with patch("harness_core.agent.run_capped", side_effect=_fake_run_capped):
                invoke_agent(prompt, Path(tmp), "claude-opus-4-8", access="write",
                            bin="claude", driver=ClaudeDriver(), log_path=log_path)

            log_text = log_path.read_text(encoding="utf-8")
            self.assertIsNone(_COMPOSITION_RE.search(log_text))


if __name__ == "__main__":
    unittest.main()
