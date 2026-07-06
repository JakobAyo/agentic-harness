"""Unit tests for `harness_core.driver` -- the claude driver's command
construction and result parsing.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import json
import unittest

from harness_core.driver import ClaudeDriver, get_driver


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


class ClaudeDriverParseResultTests(unittest.TestCase):
    def test_unwraps_the_json_result_envelope(self):
        driver = ClaudeDriver()
        raw = json.dumps({"result": "all good", "is_error": False})

        ok, text = driver.parse_result(0, raw, timed_out=False, timeout=60)

        self.assertTrue(ok)
        self.assertEqual(text, "all good")

    def test_is_error_flag_in_the_envelope_is_honoured(self):
        driver = ClaudeDriver()
        raw = json.dumps({"result": "oops", "is_error": True})

        ok, text = driver.parse_result(0, raw, timed_out=False, timeout=60)

        self.assertFalse(ok)
        self.assertEqual(text, "oops")

    def test_nonzero_exit_without_valid_json_is_treated_as_an_error(self):
        driver = ClaudeDriver()

        ok, text = driver.parse_result(1, "not json", timed_out=False, timeout=60)

        self.assertFalse(ok)
        self.assertEqual(text, "not json")

    def test_timed_out_returns_a_fallback_message_regardless_of_raw(self):
        driver = ClaudeDriver()

        ok, text = driver.parse_result(0, "partial output", timed_out=True, timeout=42)

        self.assertFalse(ok)
        self.assertIn("42s", text)


class GetDriverTests(unittest.TestCase):
    def test_returns_the_claude_driver_class(self):
        self.assertIs(get_driver("claude"), ClaudeDriver)

    def test_unknown_driver_raises_a_clear_error(self):
        with self.assertRaises(ValueError) as ctx:
            get_driver("bogus")
        self.assertIn("bogus", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
