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
from harness_core.review import parse_verdict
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


class DebugModeInvokeAgentTests(unittest.TestCase):
    """`session_recorder` is patched in every case below so these tests do
    not depend on whether util-linux `script` happens to be installed on the
    machine running them. Each fake `run_attached` plays the part of the
    recorder by writing the transcript/status files it would have produced,
    at the paths `invoke_agent` is documented to derive from `log_path`."""

    def _paths(self, tmp) -> tuple[Path, Path, Path]:
        log_path = Path(tmp) / "attempt-1.claude.log"
        return log_path, log_path.with_suffix(".session.log"), log_path.with_suffix(".status")

    def _recorded(self, transcript: str | None, status: int | None):
        """A fake `run_attached` that writes the transcript/status a real
        recorder would have, then returns 0 (the terminal emulator's exit
        code, which debug mode must not rely on)."""
        def fake_attached(cmd, *, cwd):
            if transcript is not None:
                self._transcript_path.write_text(transcript, encoding="utf-8")
            if status is not None:
                self._status_path.write_text(f"{status}\n", encoding="utf-8")
            return 0
        return fake_attached

    def test_debug_mode_never_calls_run_capped(self):
        prompt = build_prompt(_spec(), None)
        with tempfile.TemporaryDirectory() as tmp:
            log_path, self._transcript_path, self._status_path = self._paths(tmp)
            with patch("harness_core.agent.run_capped") as capped, \
                 patch("harness_core.agent.session_recorder", return_value="script"), \
                 patch("harness_core.agent.run_attached",
                       side_effect=self._recorded("done\n", 0)) as attached:
                invoke_agent(prompt, Path(tmp), "claude-sonnet-4-6", access="write",
                            bin="claude", driver=ClaudeDriver(), log_path=log_path,
                            debug=True, terminal="alacritty")

            capped.assert_not_called()
            attached.assert_called_once()
            self.assertEqual(attached.call_args.kwargs["cwd"], Path(tmp))

    def test_spawn_command_uses_the_terminal(self):
        prompt = build_prompt(_spec(), None)
        with tempfile.TemporaryDirectory() as tmp:
            log_path, self._transcript_path, self._status_path = self._paths(tmp)
            with patch("harness_core.agent.session_recorder", return_value="script"), \
                 patch("harness_core.agent.run_attached",
                       side_effect=self._recorded("done\n", 0)) as attached:
                invoke_agent(prompt, Path(tmp), "claude-sonnet-4-6", access="write",
                            bin="claude", driver=ClaudeDriver(), log_path=log_path,
                            debug=True, terminal="alacritty")

            launch_cmd = attached.call_args.args[0]
            self.assertEqual(launch_cmd[0], "alacritty")
            self.assertEqual(launch_cmd[1], "-e")

    def test_unset_terminal_falls_back_to_the_documented_default(self):
        prompt = build_prompt(_spec(), None)
        with tempfile.TemporaryDirectory() as tmp:
            log_path, self._transcript_path, self._status_path = self._paths(tmp)
            with patch("harness_core.agent.session_recorder", return_value="script"), \
                 patch("harness_core.agent.run_attached",
                       side_effect=self._recorded("done\n", 0)) as attached:
                invoke_agent(prompt, Path(tmp), "claude-sonnet-4-6", access="write",
                            bin="claude", driver=ClaudeDriver(), log_path=log_path,
                            debug=True, terminal=None)

            launch_cmd = attached.call_args.args[0]
            self.assertEqual(launch_cmd[0], "x-terminal-emulator")

    def test_transcript_text_is_returned_as_result_text(self):
        prompt = build_prompt(_spec(), None)
        with tempfile.TemporaryDirectory() as tmp:
            log_path, self._transcript_path, self._status_path = self._paths(tmp)
            with patch("harness_core.agent.session_recorder", return_value="script"), \
                 patch("harness_core.agent.run_attached",
                       side_effect=self._recorded("hello from the session\n", 0)):
                ok, result_text = invoke_agent(
                    prompt, Path(tmp), "claude-sonnet-4-6", access="write",
                    bin="claude", driver=ClaudeDriver(), log_path=log_path,
                    debug=True, terminal="alacritty")

            self.assertTrue(ok)
            self.assertIn("hello from the session", result_text)

    def test_color_coded_verdict_pass_transcript_parses_as_pass(self):
        prompt = build_prompt(_spec(), None)
        transcript = "reviewing...\n\x1b[32mVERDICT: PASS\x1b[0m\r\n"
        with tempfile.TemporaryDirectory() as tmp:
            log_path, self._transcript_path, self._status_path = self._paths(tmp)
            with patch("harness_core.agent.session_recorder", return_value="script"), \
                 patch("harness_core.agent.run_attached",
                       side_effect=self._recorded(transcript, 0)):
                ok, result_text = invoke_agent(
                    prompt, Path(tmp), "claude-sonnet-4-6", access="write",
                    bin="claude", driver=ClaudeDriver(), log_path=log_path,
                    debug=True, terminal="alacritty")

            self.assertTrue(ok)
            self.assertTrue(parse_verdict(result_text))

    def test_nonzero_agent_status_is_a_failure_even_though_emulator_exits_zero(self):
        prompt = build_prompt(_spec(), None)
        with tempfile.TemporaryDirectory() as tmp:
            log_path, self._transcript_path, self._status_path = self._paths(tmp)
            fake_attached = self._recorded("agent crashed\n", 42)
            with patch("harness_core.agent.session_recorder", return_value="script"), \
                 patch("harness_core.agent.run_attached", side_effect=fake_attached):
                ok, _ = invoke_agent(
                    prompt, Path(tmp), "claude-sonnet-4-6", access="write",
                    bin="claude", driver=ClaudeDriver(), log_path=log_path,
                    debug=True, terminal="alacritty")

            # the fake recorder mimics a real one: the emulator itself exits
            # clean (0) regardless of the agent's real (nonzero) status.
            self.assertEqual(fake_attached(cmd=None, cwd=Path(tmp)), 0)
            self.assertFalse(ok)

    def test_no_transcript_does_not_report_success(self):
        prompt = build_prompt(_spec(), None)
        with tempfile.TemporaryDirectory() as tmp:
            log_path, self._transcript_path, self._status_path = self._paths(tmp)
            with patch("harness_core.agent.session_recorder", return_value="script"), \
                 patch("harness_core.agent.run_attached",
                       side_effect=self._recorded(None, 0)):
                ok, result_text = invoke_agent(
                    prompt, Path(tmp), "claude-sonnet-4-6", access="write",
                    bin="claude", driver=ClaudeDriver(), log_path=log_path,
                    debug=True, terminal="alacritty")

            self.assertFalse(ok)
            self.assertIsNone(parse_verdict(result_text))

    def test_log_records_command_prompt_exit_code_and_session_output(self):
        prompt = build_prompt(_spec(), None)
        with tempfile.TemporaryDirectory() as tmp:
            log_path, self._transcript_path, self._status_path = self._paths(tmp)
            with patch("harness_core.agent.session_recorder", return_value="script"), \
                 patch("harness_core.agent.run_attached",
                       side_effect=self._recorded("some session output\n", 1)):
                invoke_agent(prompt, Path(tmp), "claude-sonnet-4-6", access="write",
                            bin="claude", driver=ClaudeDriver(), log_path=log_path,
                            debug=True, terminal="alacritty")

            log_text = log_path.read_text(encoding="utf-8")
            self.assertIn("DEBUG MODE", log_text)
            self.assertIn("alacritty", log_text)
            self.assertIn(prompt, log_text)
            self.assertIn("some session output", log_text)
            self.assertIn("[exit code: 1]", log_text)

    def test_unavailable_recorder_falls_back_to_the_uncaptured_launch(self):
        prompt = build_prompt(_spec(), None)
        with tempfile.TemporaryDirectory() as tmp:
            log_path, self._transcript_path, self._status_path = self._paths(tmp)
            with patch("harness_core.agent.session_recorder", return_value=None), \
                 patch("harness_core.agent.run_attached", return_value=0) as attached:
                ok, result_text = invoke_agent(
                    prompt, Path(tmp), "claude-sonnet-4-6", access="write",
                    bin="claude", driver=ClaudeDriver(), log_path=log_path,
                    debug=True, terminal="alacritty")

            launch_cmd = attached.call_args.args[0]
            self.assertEqual(launch_cmd[0], "alacritty")
            self.assertEqual(launch_cmd[1], "-e")
            self.assertIn(prompt, launch_cmd)
            self.assertNotIn("-p", launch_cmd)
            self.assertTrue(ok)
            self.assertIsNone(parse_verdict(result_text))
            log_text = log_path.read_text(encoding="utf-8")
            self.assertIn("capture unavailable", log_text)

    def test_non_debug_path_is_unchanged_when_debug_is_falsy(self):
        prompt = build_prompt(_spec(), None)
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "attempt-1.claude.log"
            with patch("harness_core.agent.run_capped", side_effect=_fake_run_capped) as capped, \
                 patch("harness_core.agent.run_attached") as attached:
                ok, result_text = invoke_agent(
                    prompt, Path(tmp), "claude-sonnet-4-6", access="write",
                    bin="claude", driver=ClaudeDriver(), log_path=log_path)

            capped.assert_called_once()
            attached.assert_not_called()
            self.assertTrue(ok)
            self.assertEqual(result_text, "ok")


if __name__ == "__main__":
    unittest.main()
