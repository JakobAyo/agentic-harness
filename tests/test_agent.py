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

from harness_core import telemetry
from harness_core.agent import GATE_SECTION_SEPARATOR, build_prompt, invoke_agent
from harness_core.config import Settings
from harness_core.driver import ClaudeDriver
from harness_core.review import parse_verdict
from harness_core.specs import Spec


def _settings(project_dir: Path, telemetry_dir: Path) -> Settings:
    return Settings(
        specs=Path("/tmp/specs"),
        project_dir=project_dir,
        state_dir=project_dir / ".harness",
        logs_root=project_dir / ".harness" / "logs",
        model="review-model",
        coding_model="coding-model",
        review_enabled=True,
        review_panel=1,
        structure_gate_enabled=False,
        max_attempts=1,
        driver=ClaudeDriver(),
        claude_bin="claude",
        package_manager="auto",
        stack="auto",
        min_coverage=0,
        verify_override=None,
        max_failure_chars=8000,
        agent_timeout=60,
        gate_timeout=60,
        debug=False,
        terminal="x-terminal-emulator",
        debug_confirm=False,
        telemetry_dir=telemetry_dir,
    )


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

    def test_small_first_gate_and_huge_second_gate_both_reach_the_coder(self):
        small_section = "$ lint\n(exit 1)\n\nlint output boom"
        huge_section = "$ pytest\n(exit 1)\n\n" + ("F" * 20000) + "AssertionError: boom"
        report = GATE_SECTION_SEPARATOR.join([small_section, huge_section])
        history = [{"attempt": 1, "report": report}]

        prompt = build_prompt(_spec(), history, max_failure_chars=2000)

        self.assertIn("$ lint", prompt)
        self.assertIn("lint output boom", prompt)
        self.assertIn("$ pytest", prompt)
        self.assertIn("AssertionError: boom", prompt)
        self.assertIn("truncated", prompt)
        history_section = prompt.split("## Your previous attempts did NOT pass", 1)[1]
        self.assertLess(len(history_section), 2600)

    def test_two_huge_gates_both_survive_within_budget(self):
        huge_a = "$ lint\n(exit 1)\n\n" + ("A" * 20000) + "TAIL_A"
        huge_b = "$ pytest\n(exit 1)\n\n" + ("B" * 20000) + "TAIL_B"
        report = GATE_SECTION_SEPARATOR.join([huge_a, huge_b])
        history = [{"attempt": 1, "report": report}]

        prompt = build_prompt(_spec(), history, max_failure_chars=2000)

        self.assertIn("$ lint", prompt)
        self.assertIn("TAIL_A", prompt)
        self.assertIn("$ pytest", prompt)
        self.assertIn("TAIL_B", prompt)
        self.assertIn("truncated", prompt)
        history_section = prompt.split("## Your previous attempts did NOT pass", 1)[1]
        self.assertLess(len(history_section), 2600)

    def test_single_gate_report_still_gets_a_plain_tail_of_the_whole_budget(self):
        section = "$ pytest\n(exit 1)\n\n" + ("Z" * 5000) + "TAIL_Z"
        history = [{"attempt": 1, "report": section}]

        prompt = build_prompt(_spec(), history, max_failure_chars=1000)

        self.assertIn("TAIL_Z", prompt)
        self.assertNotIn("truncated", prompt)

    def test_non_gate_report_is_rendered_exactly_as_today(self):
        report = ("The spec's `## Files` plan was NOT followed. Findings:\n\n"
                  + ("x" * 3000) + "TAIL_END")
        history = [{"attempt": 1, "report": report}]

        prompt = build_prompt(_spec(), history, max_failure_chars=500)

        self.assertIn("TAIL_END", prompt)
        self.assertNotIn("truncated", prompt)
        self.assertNotIn("The spec's `## Files` plan", prompt)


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


def _fake_run_capped_full_envelope(cmd, **kwargs):
    return 0, json.dumps({
        "result": "all good",
        "is_error": False,
        "total_cost_usd": 0.05,
        "duration_ms": 1200,
        "duration_api_ms": 900,
        "num_turns": 2,
        "session_id": "sess-9",
        "stop_reason": "end_turn",
        "permission_denials": [{"tool": "Bash"}],
        "usage": {"input_tokens": 10, "output_tokens": 20},
        "modelUsage": {"claude-sonnet-4-6": {"inputTokens": 10}},
    }), "", False


class AgentCallTelemetryTests(unittest.TestCase):
    """Spec S-005: `invoke_agent` emits exactly one `agent_call` telemetry
    event per call, carrying cost/token/timing usage and which prompt
    template produced it."""

    def setUp(self):
        telemetry.reset_for_tests()
        self.addCleanup(telemetry.reset_for_tests)

    def _events(self, root: Path, slug: str, run_id: str) -> list[dict]:
        # Filter out begin_run's own run_start event: these tests are only
        # about the agent_call event invoke_agent emits.
        path = root / slug / "_runs" / run_id / "events.jsonl"
        events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        return [e for e in events if e["event_type"] == "agent_call"]

    def test_headless_call_emits_one_agent_call_with_expected_fields(self):
        prompt = build_prompt(_spec(), None)
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            telemetry_dir = Path(tmp) / "telemetry"
            settings = _settings(project_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)

            log_path = project_dir / "attempt-1.claude.log"
            with patch("harness_core.agent.run_capped",
                      side_effect=_fake_run_capped_full_envelope):
                ok, result_text = invoke_agent(
                    prompt, project_dir, "claude-sonnet-4-6", access="write",
                    bin="claude", driver=ClaudeDriver(), log_path=log_path,
                    stage="coder",
                )

            events = self._events(telemetry_dir, slug, run_id)
            self.assertEqual(len(events), 1)
            event = events[0]
            self.assertEqual(event["event_type"], "agent_call")
            self.assertEqual(event["stage"], "coder")
            self.assertEqual(event["access"], "write")
            self.assertEqual(event["model"], "claude-sonnet-4-6")
            self.assertTrue(event["ok"])
            self.assertFalse(event["timed_out"])
            self.assertFalse(event["debug"])
            self.assertIsInstance(event["wall_ms"], (int, float))
            self.assertGreaterEqual(event["wall_ms"], 0)
            self.assertEqual(event["returncode"], 0)
            self.assertEqual(event["prompt_chars"], len(prompt))
            self.assertEqual(event["result_chars"], len(result_text))
            self.assertEqual(event["log_path"], str(log_path.resolve()))
            self.assertIsNotNone(event["prompt_template_hash"])
            self.assertEqual(
                event["prompt_template_hash"], telemetry.prompt_template_hash("coder"))
            self.assertEqual(event["usage"], {
                "total_cost_usd": 0.05,
                "duration_ms": 1200,
                "duration_api_ms": 900,
                "num_turns": 2,
                "session_id": "sess-9",
                "stop_reason": "end_turn",
                "permission_denials": 1,
                "input_tokens": 10,
                "output_tokens": 20,
                "cache_read_input_tokens": None,
                "cache_creation_input_tokens": None,
                "model_usage": {"claude-sonnet-4-6": {"inputTokens": 10}},
            })

    def test_no_telemetry_run_active_writes_no_file(self):
        prompt = build_prompt(_spec(), None)
        with tempfile.TemporaryDirectory() as tmp:
            telemetry_dir = Path(tmp) / "telemetry"
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            log_path = project_dir / "attempt-1.claude.log"
            with patch.dict("os.environ", {"HARNESS_TELEMETRY_DIR": str(telemetry_dir)},
                            clear=True), \
                 patch("harness_core.agent.run_capped", side_effect=_fake_run_capped):
                invoke_agent(prompt, project_dir, "claude-sonnet-4-6", access="write",
                            bin="claude", driver=ClaudeDriver(), log_path=log_path,
                            stage="coder")

            self.assertFalse(telemetry_dir.exists())

    def test_timeout_emits_a_failed_agent_call_with_no_usage(self):
        prompt = build_prompt(_spec(), None)
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            telemetry_dir = Path(tmp) / "telemetry"
            settings = _settings(project_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)

            def fake_timeout(cmd, **kwargs):
                return 124, "partial", "", True

            log_path = project_dir / "attempt-1.claude.log"
            with patch("harness_core.agent.run_capped", side_effect=fake_timeout):
                ok, result_text = invoke_agent(
                    prompt, project_dir, "claude-sonnet-4-6", access="write",
                    bin="claude", driver=ClaudeDriver(), log_path=log_path,
                    timeout=42, stage="coder",
                )

            self.assertFalse(ok)
            events = self._events(telemetry_dir, slug, run_id)
            self.assertEqual(len(events), 1)
            self.assertFalse(events[0]["ok"])
            self.assertTrue(events[0]["timed_out"])
            self.assertIsNone(events[0]["usage"])

    def test_raising_driver_call_still_emits_an_agent_call_before_propagating(self):
        prompt = build_prompt(_spec(), None)
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            telemetry_dir = Path(tmp) / "telemetry"
            settings = _settings(project_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)

            log_path = project_dir / "attempt-1.claude.log"
            with patch("harness_core.agent.run_capped",
                      side_effect=FileNotFoundError("claude: no such file")):
                with self.assertRaises(FileNotFoundError):
                    invoke_agent(
                        prompt, project_dir, "claude-sonnet-4-6", access="write",
                        bin="claude", driver=ClaudeDriver(), log_path=log_path,
                        stage="coder",
                    )

            events = self._events(telemetry_dir, slug, run_id)
            self.assertEqual(len(events), 1)
            event = events[0]
            self.assertEqual(event["event_type"], "agent_call")
            self.assertEqual(event["stage"], "coder")
            self.assertFalse(event["ok"])
            self.assertFalse(event["timed_out"])
            self.assertIsNone(event["returncode"])
            self.assertIsNone(event["usage"])

    def test_telemetry_emit_failure_does_not_change_invoke_agent_return(self):
        prompt = build_prompt(_spec(), None)
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "project"
            project_dir.mkdir()
            telemetry_dir = Path(tmp) / "telemetry"
            settings = _settings(project_dir, telemetry_dir)
            telemetry.begin_run(settings)

            log_path = project_dir / "attempt-1.claude.log"
            with patch("harness_core.agent.run_capped",
                      side_effect=_fake_run_capped_full_envelope), \
                 patch("harness_core.telemetry.emit", side_effect=RuntimeError("boom")):
                ok, result_text = invoke_agent(
                    prompt, project_dir, "claude-sonnet-4-6", access="write",
                    bin="claude", driver=ClaudeDriver(), log_path=log_path,
                    stage="coder",
                )

            self.assertTrue(ok)
            self.assertTrue(result_text)


if __name__ == "__main__":
    unittest.main()
