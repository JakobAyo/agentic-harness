"""Unit tests for `harness_core.driver` -- the claude driver's command
construction and result parsing.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import json
import unittest

from harness_core.driver import ClaudeDriver, PiDriver, get_driver


class ClaudeDriverBuildCmdTests(unittest.TestCase):
    def test_write_access_uses_the_accept_edits_permission_mode(self):
        driver = ClaudeDriver()
        cmd = driver.build_cmd("do the thing", "claude-sonnet-4-6", "write", "claude")

        self.assertEqual(cmd[0], "claude")
        self.assertEqual(cmd[cmd.index("-p") + 1], "do the thing")
        self.assertEqual(cmd[cmd.index("--model") + 1], "claude-sonnet-4-6")
        self.assertEqual(cmd[cmd.index("--permission-mode") + 1], "acceptEdits")
        self.assertEqual(cmd[cmd.index("--output-format") + 1], "json")

    def test_read_access_uses_the_plan_permission_mode(self):
        driver = ClaudeDriver()
        cmd = driver.build_cmd("review this", "claude-opus-4-8", "read", "claude")

        self.assertEqual(cmd[cmd.index("--permission-mode") + 1], "plan")

    def test_custom_permission_modes_override_the_defaults_per_role(self):
        driver = ClaudeDriver(permission_modes={"write": "bypassPermissions"})

        write_cmd = driver.build_cmd("do it", "model", "write", "claude")
        read_cmd = driver.build_cmd("review", "model", "read", "claude")

        self.assertEqual(write_cmd[write_cmd.index("--permission-mode") + 1],
                         "bypassPermissions")
        # The read role, untouched by the override, keeps its default.
        self.assertEqual(read_cmd[read_cmd.index("--permission-mode") + 1], "plan")

    def test_bin_argument_is_used_as_the_executable(self):
        driver = ClaudeDriver()
        cmd = driver.build_cmd("x", "model", "write", "/opt/claude/claude")

        self.assertEqual(cmd[0], "/opt/claude/claude")


class ClaudeDriverBuildInteractiveCmdTests(unittest.TestCase):
    def test_drops_headless_flags_but_keeps_model_and_permission_mode(self):
        driver = ClaudeDriver()
        cmd = driver.build_interactive_cmd("do the thing", "claude-sonnet-4-6",
                                           "write", "claude")

        self.assertEqual(cmd[0], "claude")
        self.assertNotIn("-p", cmd)
        self.assertNotIn("--output-format", cmd)
        self.assertEqual(cmd[cmd.index("--model") + 1], "claude-sonnet-4-6")
        self.assertEqual(cmd[cmd.index("--permission-mode") + 1], "acceptEdits")

    def test_prompt_stays_a_positional_argument(self):
        driver = ClaudeDriver()
        cmd = driver.build_interactive_cmd("seed this prompt", "model", "write", "claude")

        self.assertIn("seed this prompt", cmd)

    def test_read_access_uses_the_plan_permission_mode(self):
        driver = ClaudeDriver()
        cmd = driver.build_interactive_cmd("review this", "model", "read", "claude")

        self.assertEqual(cmd[cmd.index("--permission-mode") + 1], "plan")


class ClaudeDriverParseResultTests(unittest.TestCase):
    def test_unwraps_the_json_result_envelope(self):
        driver = ClaudeDriver()
        raw = json.dumps({"result": "all good", "is_error": False})

        ok, text, usage = driver.parse_result(0, raw, timed_out=False, timeout=60)

        self.assertTrue(ok)
        self.assertEqual(text, "all good")

    def test_is_error_flag_in_the_envelope_is_honoured(self):
        driver = ClaudeDriver()
        raw = json.dumps({"result": "oops", "is_error": True})

        ok, text, usage = driver.parse_result(0, raw, timed_out=False, timeout=60)

        self.assertFalse(ok)
        self.assertEqual(text, "oops")

    def test_nonzero_exit_without_valid_json_is_treated_as_an_error(self):
        driver = ClaudeDriver()

        ok, text, usage = driver.parse_result(1, "not json", timed_out=False, timeout=60)

        self.assertFalse(ok)
        self.assertEqual(text, "not json")
        self.assertIsNone(usage)

    def test_timed_out_returns_a_fallback_message_regardless_of_raw(self):
        driver = ClaudeDriver()

        ok, text, usage = driver.parse_result(0, "partial output", timed_out=True, timeout=42)

        self.assertFalse(ok)
        self.assertIn("42s", text)
        self.assertIsNone(usage)


class ClaudeDriverParseResultUsageTests(unittest.TestCase):
    def test_full_envelope_extracts_every_usage_field(self):
        driver = ClaudeDriver()
        raw = json.dumps({
            "result": "all good",
            "is_error": False,
            "total_cost_usd": 0.1234,
            "duration_ms": 5000,
            "duration_api_ms": 4500,
            "num_turns": 3,
            "session_id": "sess-1",
            "stop_reason": "end_turn",
            "permission_denials": [{"tool": "Bash"}, {"tool": "Write"}],
            "usage": {
                "input_tokens": 100,
                "output_tokens": 50,
                "cache_read_input_tokens": 10,
                "cache_creation_input_tokens": 5,
            },
            "modelUsage": {"claude-sonnet-4-6": {"inputTokens": 100}},
        })

        ok, text, usage = driver.parse_result(0, raw, timed_out=False, timeout=60)

        self.assertEqual(usage, {
            "total_cost_usd": 0.1234,
            "duration_ms": 5000,
            "duration_api_ms": 4500,
            "num_turns": 3,
            "session_id": "sess-1",
            "stop_reason": "end_turn",
            "permission_denials": 2,
            "input_tokens": 100,
            "output_tokens": 50,
            "cache_read_input_tokens": 10,
            "cache_creation_input_tokens": 5,
            "model_usage": {"claude-sonnet-4-6": {"inputTokens": 100}},
        })

    def test_envelope_with_missing_keys_yields_none_for_each_missing_field(self):
        driver = ClaudeDriver()
        raw = json.dumps({"result": "all good", "is_error": False})

        ok, text, usage = driver.parse_result(0, raw, timed_out=False, timeout=60)

        self.assertIsNotNone(usage)
        for key in ("total_cost_usd", "duration_ms", "duration_api_ms", "num_turns",
                    "session_id", "stop_reason", "permission_denials", "input_tokens",
                    "output_tokens", "cache_read_input_tokens",
                    "cache_creation_input_tokens", "model_usage"):
            self.assertIsNone(usage[key], key)

    def test_non_json_output_yields_no_usage(self):
        driver = ClaudeDriver()

        ok, text, usage = driver.parse_result(0, "not json", timed_out=False, timeout=60)

        self.assertIsNone(usage)


class GetDriverTests(unittest.TestCase):
    def test_returns_the_claude_driver_class(self):
        self.assertIs(get_driver("claude"), ClaudeDriver)

    def test_returns_the_pi_driver_class(self):
        self.assertIs(get_driver("pi"), PiDriver)

    def test_unknown_driver_raises_a_clear_error(self):
        with self.assertRaises(ValueError) as ctx:
            get_driver("bogus")
        self.assertIn("bogus", str(ctx.exception))


class PiDriverBuildCmdTests(unittest.TestCase):
    def test_write_access_leaves_pis_built_in_tools_in_place(self):
        driver = PiDriver()
        cmd = driver.build_cmd("do the thing", "deepseek/deepseek-v4-flash", "write", "pi")

        self.assertEqual(cmd[0], "pi")
        self.assertEqual(cmd[cmd.index("-p") + 1], "do the thing")
        self.assertEqual(cmd[cmd.index("--model") + 1], "deepseek/deepseek-v4-flash")
        self.assertIn("--approve", cmd)
        self.assertIn("--no-session", cmd)
        self.assertNotIn("--tools", cmd)
        self.assertNotIn("--permission-mode", cmd)
        self.assertNotIn("--output-format", cmd)

    def test_read_access_adds_the_read_only_tools_allowlist(self):
        driver = PiDriver()
        cmd = driver.build_cmd("review this", "deepseek/deepseek-v4-pro", "read", "pi")

        self.assertEqual(cmd[cmd.index("--tools") + 1], "read,grep,find,ls")

    def test_custom_tools_override_the_defaults_per_role(self):
        driver = PiDriver(tools={"read": "read,ls"})

        write_cmd = driver.build_cmd("do it", "model", "write", "pi")
        read_cmd = driver.build_cmd("review", "model", "read", "pi")

        self.assertNotIn("--tools", write_cmd)
        self.assertEqual(read_cmd[read_cmd.index("--tools") + 1], "read,ls")

    def test_bin_argument_is_used_as_the_executable(self):
        driver = PiDriver()
        cmd = driver.build_cmd("x", "model", "write", "/opt/pi/pi")

        self.assertEqual(cmd[0], "/opt/pi/pi")


class PiDriverBuildInteractiveCmdTests(unittest.TestCase):
    def test_write_access_drops_headless_flags_but_keeps_model_and_prompt(self):
        driver = PiDriver()
        cmd = driver.build_interactive_cmd("do the thing", "deepseek/deepseek-v4-flash",
                                           "write", "pi")

        self.assertEqual(cmd[0], "pi")
        self.assertIn("do the thing", cmd)
        self.assertEqual(cmd[cmd.index("--model") + 1], "deepseek/deepseek-v4-flash")
        self.assertNotIn("-p", cmd)
        self.assertNotIn("--approve", cmd)
        self.assertNotIn("--no-session", cmd)
        self.assertNotIn("--tools", cmd)

    def test_read_access_keeps_the_read_only_tools_allowlist(self):
        driver = PiDriver()
        cmd = driver.build_interactive_cmd("review this", "model", "read", "pi")

        self.assertEqual(cmd[cmd.index("--tools") + 1], "read,grep,find,ls")

    def test_bin_argument_is_used_as_the_executable(self):
        driver = PiDriver()
        cmd = driver.build_interactive_cmd("x", "model", "write", "/opt/pi/pi")

        self.assertEqual(cmd[0], "/opt/pi/pi")


class PiDriverParseResultTests(unittest.TestCase):
    def test_clean_exit_is_ok_with_raw_stdout_as_the_result(self):
        driver = PiDriver()

        ok, text, usage = driver.parse_result(0, "all good", timed_out=False, timeout=60)

        self.assertTrue(ok)
        self.assertEqual(text, "all good")
        self.assertIsNone(usage)

    def test_nonzero_exit_is_an_error_with_raw_stdout_preserved(self):
        driver = PiDriver()

        ok, text, usage = driver.parse_result(1, "oops, something broke", timed_out=False,
                                              timeout=60)

        self.assertFalse(ok)
        self.assertEqual(text, "oops, something broke")
        self.assertIsNone(usage)

    def test_timed_out_returns_a_fallback_message_regardless_of_raw(self):
        driver = PiDriver()

        ok, text, usage = driver.parse_result(0, "partial output", timed_out=True, timeout=42)

        self.assertFalse(ok)
        self.assertIn("42s", text)
        self.assertIsNone(usage)


if __name__ == "__main__":
    unittest.main()
