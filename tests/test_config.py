"""Unit tests for `harness_core.config` -- env-overridable defaults, in
particular how `HARNESS_DRIVER` picks up per-driver fallback models/bin/skills.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness_core import config
from harness_core.config import env_defaults, load_dotenv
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


class TelemetryEnabledDefaultTests(unittest.TestCase):
    def test_defaults_to_on(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertTrue(env_defaults()["telemetry"])

    def test_harness_telemetry_off_values_disable_it(self):
        for off in ("0", "false", "off", "no"):
            with self.subTest(off=off), \
                    patch.dict("os.environ", {"HARNESS_TELEMETRY": off}, clear=True):
                self.assertFalse(env_defaults()["telemetry"])


class UnknownDriverTests(unittest.TestCase):
    def test_unknown_harness_driver_fails_fast(self):
        with patch.dict("os.environ", {"HARNESS_DRIVER": "bogus"}, clear=True):
            with self.assertRaises(ValueError) as ctx:
                env_defaults()

        self.assertIn("bogus", str(ctx.exception))


class LoadDotenvTests(unittest.TestCase):
    """`.env` loading only ever exports `HARNESS_*` keys (plus `TERMINAL`),
    and the real environment always wins over the file."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def _write(self, name: str, text: str) -> Path:
        path = self.tmp / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_only_harness_keys_and_terminal_are_loaded(self):
        env_file = self._write(".env", (
            "HARNESS_MODEL=opus\n"
            "export HARNESS_STACK='python'\n"
            "TERMINAL=alacritty\n"
            "OPENAI_API_KEY=sk-secret\n"
            "DATABASE_URL=postgres://x\n"
            "PATH=/evil\n"))
        with patch.dict("os.environ", {"PATH": "/usr/bin"}, clear=True):
            found = load_dotenv(env_file)
            self.assertEqual(os.environ.get("HARNESS_MODEL"), "opus")
            self.assertEqual(os.environ.get("HARNESS_STACK"), "python")
            self.assertEqual(os.environ.get("TERMINAL"), "alacritty")
            self.assertNotIn("OPENAI_API_KEY", os.environ)
            self.assertNotIn("DATABASE_URL", os.environ)
            self.assertEqual(os.environ["PATH"], "/usr/bin")

        self.assertEqual(found, {"HARNESS_MODEL": "opus", "HARNESS_STACK": "python",
                                 "TERMINAL": "alacritty"})

    def test_real_environment_wins_over_the_file(self):
        env_file = self._write(".env", "HARNESS_MODEL=from-file\n")
        with patch.dict("os.environ", {"HARNESS_MODEL": "from-shell"}, clear=True):
            load_dotenv(env_file)
            self.assertEqual(os.environ["HARNESS_MODEL"], "from-shell")

    def test_explicit_missing_path_loads_nothing(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(load_dotenv(self.tmp / "nope.env"), {})
            self.assertEqual(dict(os.environ), {})

    def test_explicit_path_skips_the_cwd_lookup(self):
        self._write(".env", "HARNESS_MODEL=from-cwd\n")
        other = self._write("other.env", "HARNESS_STACK=go\n")
        with patch.dict("os.environ", {}, clear=True), \
             patch("harness_core.config.Path.cwd", return_value=self.tmp):
            load_dotenv(other)
            self.assertNotIn("HARNESS_MODEL", os.environ)
            self.assertEqual(os.environ["HARNESS_STACK"], "go")

    def test_cwd_env_is_preferred_over_the_repo_root(self):
        cwd_env = self._write(".env", "HARNESS_MODEL=from-cwd\n")
        with patch("harness_core.config.Path.cwd", return_value=self.tmp):
            self.assertEqual(config.find_dotenv(), cwd_env)

    def test_no_env_file_anywhere_returns_none(self):
        with patch("harness_core.config.Path.cwd", return_value=self.tmp), \
             patch.object(config, "REPO_ROOT", self.tmp / "repo"):
            self.assertIsNone(config.find_dotenv())


if __name__ == "__main__":
    unittest.main()
