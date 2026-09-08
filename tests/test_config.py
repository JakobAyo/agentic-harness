"""Unit tests for `harness_core.config` -- env-overridable defaults, in
particular how `HARNESS_DRIVER` picks up per-driver fallback models/bin/skills.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from harness_core.config import env_defaults
from harness_core.driver import get_driver


class DefaultDriverTests(unittest.TestCase):
    def test_unset_driver_defaults_to_claude_with_its_own_models(self):
        with patch.dict("os.environ", {}, clear=True):
            defaults = env_defaults()

        self.assertEqual(defaults["driver"], "claude")
        self.assertEqual(defaults["model"], "claude-opus-4-8")
        self.assertEqual(defaults["coding_model"], "claude-sonnet-4-6")
        self.assertEqual(defaults["claude_bin"], "claude")


class PiDriverEnvResolutionTests(unittest.TestCase):
    def test_harness_driver_pi_resolves_the_pi_bin(self):
        with patch.dict("os.environ", {"HARNESS_DRIVER": "pi"}, clear=True):
            defaults = env_defaults()

        self.assertEqual(defaults["driver"], "pi")
        self.assertEqual(defaults["pi_bin"], "pi")

    def test_harness_driver_pi_resolves_the_deepseek_default_models(self):
        with patch.dict("os.environ", {"HARNESS_DRIVER": "pi"}, clear=True):
            defaults = env_defaults()

        self.assertEqual(defaults["model"], "deepseek/deepseek-v4-pro")
        self.assertEqual(defaults["coding_model"], "deepseek/deepseek-v4-flash")

    def test_harness_driver_pi_maps_to_the_dot_pi_skills_directory(self):
        with patch.dict("os.environ", {"HARNESS_DRIVER": "pi"}, clear=True):
            defaults = env_defaults()

        driver_cls = get_driver(defaults["driver"])
        self.assertEqual(driver_cls.skills_dir_name, ".pi")

    def test_harness_pi_bin_overrides_the_default(self):
        with patch.dict("os.environ", {"HARNESS_DRIVER": "pi",
                                        "HARNESS_PI_BIN": "/opt/pi/pi"}, clear=True):
            defaults = env_defaults()

        self.assertEqual(defaults["pi_bin"], "/opt/pi/pi")

    def test_harness_model_override_still_wins_over_the_driver_default(self):
        with patch.dict("os.environ", {"HARNESS_DRIVER": "pi",
                                        "HARNESS_MODEL": "deepseek/custom"}, clear=True):
            defaults = env_defaults()

        self.assertEqual(defaults["model"], "deepseek/custom")

    def test_pi_bin_default_is_available_even_when_claude_is_active(self):
        # Both drivers' bin defaults are always resolved so --driver can pick
        # one at CLI-parse time without re-running env resolution.
        with patch.dict("os.environ", {}, clear=True):
            defaults = env_defaults()

        self.assertEqual(defaults["claude_bin"], "claude")
        self.assertEqual(defaults["pi_bin"], "pi")


class ToolAllowlistDefaultsTests(unittest.TestCase):
    def test_defaults_are_read_only_for_review_and_unrestricted_for_coder(self):
        with patch.dict("os.environ", {}, clear=True):
            defaults = env_defaults()

        self.assertEqual(defaults["review_tools"], "read,grep,find,ls")
        self.assertEqual(defaults["coder_tools"], "")

    def test_env_vars_override_the_tool_allowlist_defaults(self):
        with patch.dict("os.environ", {"HARNESS_REVIEW_TOOLS": "read,ls",
                                        "HARNESS_CODER_TOOLS": "read,bash,edit"},
                        clear=True):
            defaults = env_defaults()

        self.assertEqual(defaults["review_tools"], "read,ls")
        self.assertEqual(defaults["coder_tools"], "read,bash,edit")


class DebugModeTests(unittest.TestCase):
    def test_defaults_to_off(self):
        with patch.dict("os.environ", {}, clear=True):
            defaults = env_defaults()

        self.assertFalse(defaults["debug"])

    def test_harness_debug_env_var_turns_it_on(self):
        with patch.dict("os.environ", {"HARNESS_DEBUG": "1"}, clear=True):
            defaults = env_defaults()

        self.assertTrue(defaults["debug"])


class TerminalResolutionTests(unittest.TestCase):
    def test_terminal_env_var_set_is_used_verbatim(self):
        with patch.dict("os.environ", {"TERMINAL": "alacritty"}, clear=True):
            defaults = env_defaults()

        self.assertEqual(defaults["terminal"], "alacritty")

    def test_terminal_env_var_unset_falls_back_to_the_documented_default(self):
        with patch.dict("os.environ", {}, clear=True):
            defaults = env_defaults()

        self.assertEqual(defaults["terminal"], "x-terminal-emulator")


class DebugConfirmModeTests(unittest.TestCase):
    def test_defaults_to_off(self):
        with patch.dict("os.environ", {}, clear=True):
            defaults = env_defaults()

        self.assertFalse(defaults["debug_confirm"])

    def test_harness_debug_confirm_env_var_turns_it_on(self):
        with patch.dict("os.environ", {"HARNESS_DEBUG_CONFIRM": "1"}, clear=True):
            defaults = env_defaults()

        self.assertTrue(defaults["debug_confirm"])

    def test_harness_debug_confirm_env_var_off_values_stay_off(self):
        for off in ("0", "false", "no", "off"):
            with patch.dict("os.environ", {"HARNESS_DEBUG_CONFIRM": off}, clear=True):
                defaults = env_defaults()
            self.assertFalse(defaults["debug_confirm"], f"{off!r} should mean off")


class BaselineGatesModeTests(unittest.TestCase):
    def test_defaults_to_on(self):
        with patch.dict("os.environ", {}, clear=True):
            defaults = env_defaults()

        self.assertTrue(defaults["baseline_gates"])

    def test_harness_baseline_gates_env_var_off_values_stay_off(self):
        for off in ("0", "false", "no", "off"):
            with patch.dict("os.environ", {"HARNESS_BASELINE_GATES": off}, clear=True):
                defaults = env_defaults()
            self.assertFalse(defaults["baseline_gates"], f"{off!r} should mean off")

    def test_harness_baseline_gates_env_var_on_stays_on(self):
        with patch.dict("os.environ", {"HARNESS_BASELINE_GATES": "1"}, clear=True):
            defaults = env_defaults()

        self.assertTrue(defaults["baseline_gates"])


class TelemetryDirDefaultTests(unittest.TestCase):
    def test_defaults_to_none(self):
        with patch.dict("os.environ", {}, clear=True):
            defaults = env_defaults()

        self.assertIsNone(defaults["telemetry_dir"])

    def test_harness_telemetry_dir_env_var_overrides_the_default(self):
        with patch.dict("os.environ", {"HARNESS_TELEMETRY_DIR": "/tmp/telemetry"},
                        clear=True):
            defaults = env_defaults()

        self.assertEqual(defaults["telemetry_dir"], "/tmp/telemetry")


class UnknownDriverTests(unittest.TestCase):
    def test_unknown_harness_driver_fails_fast(self):
        with patch.dict("os.environ", {"HARNESS_DRIVER": "bogus"}, clear=True):
            with self.assertRaises(ValueError) as ctx:
                env_defaults()

        self.assertIn("bogus", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
