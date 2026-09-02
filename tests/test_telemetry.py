"""Unit tests for `harness_core.telemetry` -- location resolution, the
project slug, run ids, event routing, envelope shape, and the
never-fails-a-run guarantees.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from harness_core import telemetry
from harness_core.config import Settings
from harness_core.driver import ClaudeDriver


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


class PlatformDefaultTests(unittest.TestCase):
    def test_windows_uses_localappdata(self):
        with patch("harness_core.telemetry.sys.platform", "win32"), \
             patch.dict("os.environ", {"LOCALAPPDATA": r"C:\Users\jakob\AppData\Local"},
                        clear=True):
            result = telemetry.default_dir()

        self.assertEqual(
            result,
            Path(r"C:\Users\jakob\AppData\Local") / "agentic-harness" / "telemetry")

    def test_windows_falls_back_when_localappdata_unset(self):
        with patch("harness_core.telemetry.sys.platform", "win32"), \
             patch.dict("os.environ", {}, clear=True):
            result = telemetry.default_dir()

        self.assertEqual(
            result,
            Path.home() / "AppData" / "Local" / "agentic-harness" / "telemetry")

    def test_macos_uses_application_support(self):
        with patch("harness_core.telemetry.sys.platform", "darwin"), \
             patch.dict("os.environ", {}, clear=True):
            result = telemetry.default_dir()

        self.assertEqual(
            result,
            Path.home() / "Library" / "Application Support"
            / "agentic-harness" / "telemetry")

    def test_linux_uses_xdg_data_home(self):
        with patch("harness_core.telemetry.sys.platform", "linux"), \
             patch.dict("os.environ", {"XDG_DATA_HOME": "/home/jakob/.data"}, clear=True):
            result = telemetry.default_dir()

        self.assertEqual(
            result, Path("/home/jakob/.data") / "agentic-harness" / "telemetry")

    def test_linux_falls_back_when_xdg_data_home_unset(self):
        with patch("harness_core.telemetry.sys.platform", "linux"), \
             patch.dict("os.environ", {}, clear=True):
            result = telemetry.default_dir()

        self.assertEqual(
            result, Path.home() / ".local" / "share" / "agentic-harness" / "telemetry")

    def test_linux_falls_back_when_xdg_data_home_empty(self):
        with patch("harness_core.telemetry.sys.platform", "linux"), \
             patch.dict("os.environ", {"XDG_DATA_HOME": ""}, clear=True):
            result = telemetry.default_dir()

        self.assertEqual(
            result, Path.home() / ".local" / "share" / "agentic-harness" / "telemetry")


class ResolveDirPrecedenceTests(unittest.TestCase):
    def test_env_var_overrides_the_platform_default(self):
        with patch.dict("os.environ", {"HARNESS_TELEMETRY_DIR": "relative-dir"},
                        clear=True):
            result = telemetry.resolve_dir()

        self.assertEqual(result, (Path.cwd() / "relative-dir").resolve())

    def test_cli_flag_beats_the_env_var(self):
        with patch.dict("os.environ", {"HARNESS_TELEMETRY_DIR": "/from/env"},
                        clear=True):
            result = telemetry.resolve_dir("/from/flag")

        self.assertEqual(result, Path("/from/flag").resolve())

    def test_no_override_falls_back_to_platform_default(self):
        with patch.dict("os.environ", {}, clear=True):
            result = telemetry.resolve_dir()

        self.assertEqual(result, telemetry.default_dir())

    def test_result_is_always_absolute(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertTrue(telemetry.resolve_dir("some/relative/path").is_absolute())


class ProjectSlugTests(unittest.TestCase):
    def test_slug_has_sanitised_dirname_and_8_hex_chars(self):
        slug = telemetry.project_slug(Path("/home/jakob/my-project"))
        dirname, _, suffix = slug.rpartition("-")

        self.assertEqual(dirname, "my-project")
        self.assertRegex(suffix, r"^[0-9a-f]{8}$")

    def test_unsafe_characters_are_replaced_with_a_dash(self):
        slug = telemetry.project_slug(Path("/home/jakob/my project! (v2)"))

        self.assertTrue(slug.startswith("my-project---v2--"))

    def test_same_path_yields_the_same_slug(self):
        p = Path("/home/jakob/repo")
        self.assertEqual(telemetry.project_slug(p), telemetry.project_slug(p))

    def test_same_dirname_different_path_yields_different_slugs(self):
        a = telemetry.project_slug(Path("/home/jakob/repo"))
        b = telemetry.project_slug(Path("/home/other/repo"))

        self.assertNotEqual(a, b)


class RunIdShapeTests(unittest.TestCase):
    def setUp(self):
        telemetry.reset_for_tests()
        self.addCleanup(telemetry.reset_for_tests)

    def test_current_run_id_is_none_before_begin_run(self):
        self.assertIsNone(telemetry.current_run_id())

    def test_begin_run_generates_a_well_formed_run_id(self, tmp_path=None):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            settings = _settings(Path(d) / "project", Path(d) / "telemetry")
            run_id = telemetry.begin_run(settings)

        self.assertRegex(run_id, r"^\d{8}T\d{6}Z-[0-9a-f]{6}$")
        self.assertEqual(telemetry.current_run_id(), run_id)

    def test_begin_run_creates_the_runs_directory_and_readme(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            telemetry_dir = Path(d) / "telemetry"
            settings = _settings(Path(d) / "project", telemetry_dir)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(settings.project_dir)

            self.assertTrue((telemetry_dir / slug / "_runs" / run_id).is_dir())
            self.assertTrue((telemetry_dir / "README.md").is_file())


class EmitInactiveUntilBegunTests(unittest.TestCase):
    def setUp(self):
        telemetry.reset_for_tests()
        self.addCleanup(telemetry.reset_for_tests)

    def test_emit_before_begin_run_creates_nothing(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            with patch.dict("os.environ", {"HARNESS_TELEMETRY_DIR": d}, clear=True):
                telemetry.emit("agent_call", foo="bar")

            self.assertEqual(list(Path(d).iterdir()), [])


class EmitRoutingAndEnvelopeTests(unittest.TestCase):
    def setUp(self):
        telemetry.reset_for_tests()
        self.addCleanup(telemetry.reset_for_tests)
        import tempfile
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.root = Path(self._tmpdir.name) / "telemetry"
        self.project_dir = Path(self._tmpdir.name) / "project"
        self.settings = _settings(self.project_dir, self.root)
        self.run_id = telemetry.begin_run(self.settings)
        self.slug = telemetry.project_slug(self.project_dir)

    def _read_events(self, path: Path) -> list[dict]:
        lines = path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    def test_emit_without_spec_context_writes_to_the_runs_scoped_file(self):
        telemetry.emit("agent_call", foo="bar")

        path = self.root / self.slug / "_runs" / self.run_id / "events.jsonl"
        events = self._read_events(path)

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_type"], "agent_call")
        self.assertEqual(events[0]["foo"], "bar")
        self.assertIsNone(events[0]["spec_id"])

    def test_emit_with_spec_context_writes_to_the_spec_scoped_file(self):
        telemetry.set_spec_context("S-004", "deadbeef")
        telemetry.set_attempt(2)
        telemetry.emit("gate_run", stage="verify", command="pytest")

        path = self.root / self.slug / "S-004" / self.run_id / "events.jsonl"
        events = self._read_events(path)

        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["spec_id"], "S-004")
        self.assertEqual(event["spec_content_hash"], "deadbeef")
        self.assertEqual(event["attempt"], 2)
        self.assertEqual(event["stage"], "verify")
        self.assertEqual(event["command"], "pytest")

        run_scoped = self.root / self.slug / "_runs" / self.run_id / "events.jsonl"
        self.assertFalse(run_scoped.exists())

    def test_clear_spec_context_routes_back_to_the_runs_scoped_file(self):
        telemetry.set_spec_context("S-004", "deadbeef")
        telemetry.clear_spec_context()
        telemetry.emit("spec_outcome")

        path = self.root / self.slug / "_runs" / self.run_id / "events.jsonl"
        events = self._read_events(path)

        self.assertIsNone(events[0]["spec_id"])
        self.assertIsNone(events[0]["attempt"])

    def test_envelope_has_every_required_key(self):
        telemetry.emit("agent_call", role="coder")

        path = self.root / self.slug / "_runs" / self.run_id / "events.jsonl"
        event = self._read_events(path)[0]

        for key in ("schema_version", "event_type", "timestamp", "run_id",
                    "harness_version", "driver", "project_slug", "spec_id",
                    "spec_content_hash", "attempt", "stage"):
            self.assertIn(key, event)
        self.assertEqual(event["schema_version"], 1)
        self.assertEqual(event["driver"], "claude")
        self.assertEqual(event["project_slug"], self.slug)
        self.assertEqual(event["run_id"], self.run_id)
        self.assertRegex(event["timestamp"],
                          r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")

    def test_multiple_emits_append_one_json_object_per_line(self):
        telemetry.emit("agent_call")
        telemetry.emit("gate_run")
        telemetry.emit("verdict")

        path = self.root / self.slug / "_runs" / self.run_id / "events.jsonl"
        raw_lines = path.read_text(encoding="utf-8").splitlines()

        self.assertEqual(len(raw_lines), 3)
        for line in raw_lines:
            self.assertFalse(line.startswith(" "))  # no pretty-printed indent
            json.loads(line)  # each line stands alone as valid JSON
        types = [json.loads(line)["event_type"] for line in raw_lines]
        self.assertEqual(types, ["agent_call", "gate_run", "verdict"])


class PromptTemplateHashTests(unittest.TestCase):
    def test_known_stage_returns_a_stable_sha256_hex_digest(self):
        first = telemetry.prompt_template_hash("coder")
        second = telemetry.prompt_template_hash("coder")

        self.assertIsNotNone(first)
        self.assertRegex(first, r"^[0-9a-f]{64}$")
        self.assertEqual(first, second)

    def test_every_documented_stage_resolves_to_a_hash(self):
        for stage in ("coder", "acceptance", "structure", "commit", "readme"):
            self.assertIsNotNone(telemetry.prompt_template_hash(stage), stage)

    def test_different_stages_hash_differently(self):
        hashes = {stage: telemetry.prompt_template_hash(stage)
                 for stage in ("coder", "acceptance", "structure", "commit", "readme")}

        self.assertEqual(len(set(hashes.values())), len(hashes))

    def test_unknown_stage_returns_none(self):
        self.assertIsNone(telemetry.prompt_template_hash("bogus"))

    def test_none_stage_returns_none(self):
        self.assertIsNone(telemetry.prompt_template_hash(None))


class NeverRaisesTests(unittest.TestCase):
    def setUp(self):
        telemetry.reset_for_tests()
        self.addCleanup(telemetry.reset_for_tests)

    def test_emit_into_an_unwritable_directory_does_not_raise(self):
        import contextlib
        import io
        import stat
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "telemetry"
            settings = _settings(Path(d) / "project", root)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(settings.project_dir)
            run_dir = root / slug / "_runs" / run_id

            # chmod the leaf run dir itself (not an ancestor): it already
            # exists, so `mkdir(parents=True, exist_ok=True)` still succeeds,
            # but creating the new `events.jsonl` file inside it must fail.
            run_dir.chmod(0o500)  # read+execute only: no new files inside it
            try:
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    telemetry.emit("agent_call")  # must not raise
                    telemetry.emit("gate_run")  # must not add a 2nd warning
            finally:
                run_dir.chmod(stat.S_IRWXU)

            self.assertFalse((run_dir / "events.jsonl").exists())
            warnings = [line for line in stderr.getvalue().splitlines()
                        if line.startswith("[telemetry]")]
            self.assertEqual(len(warnings), 1)

    def test_begin_run_into_an_unwritable_root_does_not_raise(self):
        import stat
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            parent = Path(d) / "locked"
            parent.mkdir()
            parent.chmod(0o500)
            try:
                settings = _settings(Path(d) / "project", parent / "telemetry")
                run_id = telemetry.begin_run(settings)  # must not raise
                self.assertIsNone(run_id)
                self.assertIsNone(telemetry.current_run_id())
            finally:
                parent.chmod(stat.S_IRWXU)

    def test_emit_with_a_non_serialisable_field_does_not_raise(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            settings = _settings(Path(d) / "project", Path(d) / "telemetry")
            telemetry.begin_run(settings)

            telemetry.emit("agent_call", bad=object())  # must not raise


if __name__ == "__main__":
    unittest.main()
