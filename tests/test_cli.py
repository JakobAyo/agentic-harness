"""Unit tests for `harness_core.cli` -- run-crash telemetry wiring (S-010).

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from harness_core import cli, telemetry
from harness_core.specs import Spec


class RunSpecsCrashWiringTests(unittest.TestCase):
    def setUp(self):
        telemetry.reset_for_tests()
        self.addCleanup(telemetry.reset_for_tests)

    def _spec(self, tmp: Path) -> Spec:
        path = tmp / "S-1.md"
        path.write_text("## Goal\n\nDo a thing.\n", encoding="utf-8")
        return Spec(id="S-1", title="Do a thing", verify=None, body="",
                   path=path, content_hash="hash-S-1")

    def test_run_specs_raising_writes_crash_json_and_the_exception_propagates(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            project_dir = tmp / "project"
            project_dir.mkdir()  # not a git repo -- skips the dirty-tree check
            telemetry_dir = tmp / "telemetry"
            spec = self._spec(tmp)

            argv = [
                "harness",
                "--specs", str(tmp / "specs"),
                "--project-dir", str(project_dir),
                "--telemetry-dir", str(telemetry_dir),
            ]

            with patch.dict("os.environ", {}, clear=True), \
                 patch.object(sys, "argv", argv), \
                 patch("harness_core.cli.load_specs", return_value=[spec]), \
                 patch("harness_core.cli.subprocess.run",
                      return_value=MagicMock(returncode=0)), \
                 patch("harness_core.cli.sync_agent_skills", return_value=[]), \
                 patch("harness_core.cli.run_specs", side_effect=RuntimeError("kaboom")):
                with self.assertRaises(RuntimeError):
                    cli.main()

            slug = telemetry.project_slug(project_dir)
            run_dirs = list((telemetry_dir / slug / "_runs").iterdir())
            self.assertEqual(len(run_dirs), 1)
            run_dir = run_dirs[0]

            crash = json.loads((run_dir / "crash.json").read_text(encoding="utf-8"))
            self.assertEqual(crash["exception_type"], "RuntimeError")
            self.assertEqual(crash["message"], "kaboom")
            self.assertIn("RuntimeError: kaboom", crash["traceback"])
            self.assertFalse(crash["interrupted"])

            run_json = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(run_json["planned_spec_ids"], ["S-1"])
            self.assertIsNone(run_json["exit_code"])
            self.assertIsNotNone(run_json["ended_at"])


class BaselineGatesFlagTests(unittest.TestCase):
    """Spec S-018: `--no-baseline-gates` / `HARNESS_BASELINE_GATES` flow
    through to `Settings.baseline_gates_enabled`, on by default."""

    def _settings(self, argv_extra: list[str] | None = None, env: dict | None = None):
        with patch.dict("os.environ", env or {}, clear=True):
            defaults = cli.env_defaults()
            args = cli.build_parser(defaults).parse_args(
                ["--specs", "/tmp/specs", "--project-dir", "/tmp/project"]
                + (argv_extra or []))
            return cli.settings_from_args(args)

    def test_defaults_to_enabled(self):
        settings = self._settings()
        self.assertTrue(settings.baseline_gates_enabled)

    def test_no_baseline_gates_flag_disables_it(self):
        settings = self._settings(["--no-baseline-gates"])
        self.assertFalse(settings.baseline_gates_enabled)

    def test_env_var_off_disables_it(self):
        settings = self._settings(env={"HARNESS_BASELINE_GATES": "0"})
        self.assertFalse(settings.baseline_gates_enabled)

    def test_cli_flag_overrides_env_var(self):
        settings = self._settings(["--no-baseline-gates"],
                                  env={"HARNESS_BASELINE_GATES": "1"})
        self.assertFalse(settings.baseline_gates_enabled)


class NoTelemetryFlagTests(unittest.TestCase):
    def _settings(self, argv_extra: list[str] | None = None, env: dict | None = None):
        with patch.dict("os.environ", env or {}, clear=True):
            defaults = cli.env_defaults()
            args = cli.build_parser(defaults).parse_args(
                ["--specs", "/tmp/specs", "--project-dir", "/tmp/project"]
                + (argv_extra or []))
            return cli.settings_from_args(args)

    def test_defaults_to_enabled(self):
        self.assertTrue(self._settings().telemetry_enabled)

    def test_flag_disables_it(self):
        self.assertFalse(self._settings(["--no-telemetry"]).telemetry_enabled)

    def test_env_var_disables_it(self):
        self.assertFalse(
            self._settings(env={"HARNESS_TELEMETRY": "off"}).telemetry_enabled)

    def test_full_run_with_flag_writes_no_telemetry(self):
        telemetry.reset_for_tests()
        self.addCleanup(telemetry.reset_for_tests)
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            project_dir = tmp / "project"
            project_dir.mkdir()
            telemetry_dir = tmp / "telemetry"
            spec_path = tmp / "S-1.md"
            spec_path.write_text("## Goal\n\nx\n", encoding="utf-8")
            spec = Spec(id="S-1", title="x", verify=None, body="",
                        path=spec_path, content_hash="h")
            argv = ["--specs", str(tmp), "--project-dir", str(project_dir),
                    "--telemetry-dir", str(telemetry_dir), "--no-telemetry"]
            with patch.dict("os.environ", {}, clear=True), \
                 patch("harness_core.cli.load_dotenv", return_value={}), \
                 patch("harness_core.cli.find_dotenv", return_value=None), \
                 patch("harness_core.cli.load_specs", return_value=[spec]), \
                 patch("harness_core.cli.subprocess.run",
                       return_value=MagicMock(returncode=0)), \
                 patch("harness_core.cli.sync_agent_skills", return_value=[]), \
                 patch("harness_core.cli.run_specs", return_value=0), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(argv), 0)

            self.assertFalse(telemetry_dir.exists())


class StateDirExcludeWiringTests(unittest.TestCase):
    """A real run git-excludes the in-project state dir before the dirty-tree
    check; --dry-run leaves the target repo untouched."""

    def setUp(self):
        telemetry.reset_for_tests()
        self.addCleanup(telemetry.reset_for_tests)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.project = self.tmp / "project"
        self.project.mkdir()
        import subprocess
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        self.exclude = self.project / ".git" / "info" / "exclude"
        spec_path = self.tmp / "S-1.md"
        spec_path.write_text("## Goal\n\nx\n", encoding="utf-8")
        self.spec = Spec(id="S-1", title="x", verify=None, body="",
                         path=spec_path, content_hash="h")

    def _main(self, extra: list[str]) -> int:
        import subprocess
        real_run = subprocess.run

        def fake_run(cmd, *a, **kw):  # only the driver preflight is faked
            if cmd and cmd[0] == "git":
                return real_run(cmd, *a, **kw)
            return MagicMock(returncode=0)

        argv = ["--specs", str(self.tmp), "--project-dir", str(self.project),
                "--no-telemetry"] + extra
        with patch.dict("os.environ", {"PATH": os.environ.get("PATH", "")}, clear=True), \
             patch("harness_core.cli.find_dotenv", return_value=None), \
             patch("harness_core.cli.load_specs", return_value=[self.spec]), \
             patch("harness_core.cli.subprocess.run", side_effect=fake_run), \
             patch("harness_core.cli.sync_agent_skills", return_value=[]), \
             patch("harness_core.cli.run_specs", return_value=0), \
             contextlib.redirect_stdout(io.StringIO()), \
             contextlib.redirect_stderr(io.StringIO()):
            return cli.main(argv)

    def _exclude_lines(self) -> list[str]:
        if not self.exclude.is_file():
            return []
        return self.exclude.read_text(encoding="utf-8").splitlines()

    def test_run_excludes_default_state_dir(self):
        self.assertEqual(self._main([]), 0)
        self.assertIn("/.harness/", self._exclude_lines())

    def test_leftover_state_dir_does_not_trip_the_dirty_check(self):
        (self.project / ".harness" / "logs").mkdir(parents=True)
        (self.project / ".harness" / "state.json").write_text("{}")

        self.assertEqual(self._main([]), 0)

    def test_custom_state_dir_inside_project_is_excluded(self):
        self.assertEqual(self._main(["--state-dir", str(self.project / "var" / "h")]), 0)
        self.assertIn("/var/h/", self._exclude_lines())

    def test_dry_run_does_not_touch_the_exclude_file(self):
        before = self._exclude_lines()
        self.assertEqual(self._main(["--dry-run"]), 0)
        self.assertEqual(self._exclude_lines(), before)


class EnvFileTests(unittest.TestCase):
    """`--env-file` picks the only .env file read; the loaded file is
    announced with one stderr line, and nothing is printed when none is."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.project = self.tmp / "project"
        self.project.mkdir()
        spec_path = self.tmp / "S-1.md"
        spec_path.write_text("## Goal\n\nx\n", encoding="utf-8")
        self.spec = Spec(id="S-1", title="x", verify=None, body="",
                         path=spec_path, content_hash="h")

    def _main(self, argv: list[str], env: dict | None = None):
        out, err = io.StringIO(), io.StringIO()
        with patch.dict("os.environ", env or {}, clear=True), \
             patch("harness_core.config.Path.cwd", return_value=self.tmp), \
             patch("harness_core.config.REPO_ROOT", self.tmp / "repo"), \
             patch("harness_core.cli.load_specs", return_value=[self.spec]), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv)
            environ = dict(os.environ)
        return code, out.getvalue(), err.getvalue(), environ

    def test_env_file_is_loaded_filtered_and_announced(self):
        env_file = self.tmp / "custom.env"
        env_file.write_text(f"HARNESS_SPECS={self.tmp}\nSECRET_TOKEN=abc\n",
                            encoding="utf-8")
        code, out, err, environ = self._main(
            ["--env-file", str(env_file), "--project-dir", str(self.project), "--list"])

        self.assertEqual(code, 0)
        self.assertEqual(err, f"harness: loaded settings from {env_file.resolve()}\n")
        self.assertNotIn("harness: loaded", out)
        self.assertEqual(environ.get("HARNESS_SPECS"), str(self.tmp))
        self.assertNotIn("SECRET_TOKEN", environ)

    def test_env_file_replaces_the_cwd_dotenv(self):
        (self.tmp / ".env").write_text("HARNESS_MODEL=from-cwd\n", encoding="utf-8")
        env_file = self.tmp / "custom.env"
        env_file.write_text("HARNESS_STACK=go\n", encoding="utf-8")
        code, _, err, environ = self._main(
            ["--env-file", str(env_file), "--specs", str(self.tmp),
             "--project-dir", str(self.project), "--list"])

        self.assertEqual(code, 0)
        self.assertNotIn("HARNESS_MODEL", environ)
        self.assertEqual(environ.get("HARNESS_STACK"), "go")
        self.assertIn(str(env_file.resolve()), err)

    def test_cwd_dotenv_is_announced(self):
        (self.tmp / ".env").write_text("HARNESS_MODEL=m\n", encoding="utf-8")
        code, _, err, _ = self._main(
            ["--specs", str(self.tmp), "--project-dir", str(self.project), "--list"])

        self.assertEqual(code, 0)
        self.assertEqual(err, f"harness: loaded settings from {self.tmp / '.env'}\n")

    def test_no_env_file_prints_nothing_to_stderr(self):
        code, _, err, _ = self._main(
            ["--specs", str(self.tmp), "--project-dir", str(self.project), "--list"])

        self.assertEqual(code, 0)
        self.assertEqual(err, "")

    def test_missing_env_file_is_an_error(self):
        code, _, err, _ = self._main(
            ["--env-file", str(self.tmp / "missing.env"), "--specs", str(self.tmp),
             "--project-dir", str(self.project), "--list"])

        self.assertEqual(code, 2)
        self.assertIn("does not exist", err)


if __name__ == "__main__":
    unittest.main()
