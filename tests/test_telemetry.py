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


class TelemetryOptOutTests(unittest.TestCase):
    """`HARNESS_TELEMETRY=0` / `--no-telemetry` (Settings.telemetry_enabled)
    disable telemetry completely: no directory is created, nothing written."""

    def setUp(self):
        telemetry.reset_for_tests()
        self.addCleanup(telemetry.reset_for_tests)

    def _assert_nothing_written(self, settings, telemetry_dir: Path) -> None:
        self.assertIsNone(telemetry.begin_run(settings))
        self.assertIsNone(telemetry.current_run_id())
        telemetry.emit("agent_call", foo="bar")
        telemetry.end_run(0)
        self.assertFalse(telemetry_dir.exists())

    def test_settings_flag_disables_everything(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            telemetry_dir = Path(d) / "telemetry"
            settings = _settings(Path(d) / "project", telemetry_dir)
            settings.telemetry_enabled = False
            self._assert_nothing_written(settings, telemetry_dir)

    def test_env_var_off_values_disable_everything(self):
        import tempfile
        for off in ("0", "false", "OFF", "no", " False "):
            with self.subTest(off=off), tempfile.TemporaryDirectory() as d, \
                    patch.dict("os.environ", {"HARNESS_TELEMETRY": off}):
                telemetry_dir = Path(d) / "telemetry"
                settings = _settings(Path(d) / "project", telemetry_dir)
                self._assert_nothing_written(settings, telemetry_dir)

    def test_env_var_on_values_keep_it_enabled(self):
        for on in ("1", "true", "yes", ""):
            with self.subTest(on=on), patch.dict("os.environ", {"HARNESS_TELEMETRY": on}):
                self.assertFalse(telemetry.disabled_by_env())

    def test_root_is_created_owner_only(self):
        import os
        import stat
        import tempfile
        if os.name != "posix":
            self.skipTest("POSIX permissions only")
        with tempfile.TemporaryDirectory() as d:
            telemetry_dir = Path(d) / "nested" / "telemetry"
            settings = _settings(Path(d) / "project", telemetry_dir)
            self.assertIsNotNone(telemetry.begin_run(settings))
            mode = stat.S_IMODE(telemetry_dir.stat().st_mode)
            self.assertEqual(mode, 0o700)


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
        # begin_run (in setUp) already emitted a run_start event here.
        telemetry.emit("agent_call", foo="bar")

        path = self.root / self.slug / "_runs" / self.run_id / "events.jsonl"
        events = self._read_events(path)

        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["event_type"], "run_start")
        self.assertEqual(events[1]["event_type"], "agent_call")
        self.assertEqual(events[1]["foo"], "bar")
        self.assertIsNone(events[1]["spec_id"])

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

        # The gate_run event must not have landed in the run-scoped file
        # alongside begin_run's own run_start event.
        run_scoped = self.root / self.slug / "_runs" / self.run_id / "events.jsonl"
        run_scoped_events = self._read_events(run_scoped)
        self.assertEqual([e["event_type"] for e in run_scoped_events], ["run_start"])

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

        # begin_run (in setUp) already emitted a leading run_start line.
        self.assertEqual(len(raw_lines), 4)
        for line in raw_lines:
            self.assertFalse(line.startswith(" "))  # no pretty-printed indent
            json.loads(line)  # each line stands alone as valid JSON
        types = [json.loads(line)["event_type"] for line in raw_lines]
        self.assertEqual(types, ["run_start", "agent_call", "gate_run", "verdict"])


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


class NormalizeFailureReportTests(unittest.TestCase):
    """Spec S-008: normalisation strips ANSI, lower-cases, collapses digit
    runs to a single `0`, and collapses whitespace, so reports differing only
    in timestamps/durations/line-numbers/colour compare equal."""

    def test_ansi_escapes_are_stripped(self):
        text = "\x1b[31mFAILED\x1b[0m tests/test_foo.py::test_bar"
        self.assertNotIn("\x1b", telemetry.normalize_failure_report(text))

    def test_lower_cased(self):
        self.assertEqual(telemetry.normalize_failure_report("FAILED Test"),
                         "failed test")

    def test_digit_runs_collapse_to_a_single_zero(self):
        text = "line 42, took 12.345s, 7 tests failed"
        normalized = telemetry.normalize_failure_report(text)
        self.assertEqual(normalized, "line 0, took 0.0s, 0 tests failed")

    def test_whitespace_collapsed_to_single_spaces(self):
        text = "line1\n\n   line2\t\tline3"
        normalized = telemetry.normalize_failure_report(text)
        self.assertNotIn("  ", normalized)
        self.assertNotIn("\n", normalized)
        self.assertNotIn("\t", normalized)

    def test_reports_differing_only_in_volatile_details_normalise_identically(self):
        a = "\x1b[31mFAILED\x1b[0m at 2026-01-01T10:00:00 line 42 (took 1.2s)"
        b = "\x1b[31mFAILED\x1b[0m at 2026-06-15T08:30:12 line 99 (took 3.7s)"
        self.assertEqual(telemetry.normalize_failure_report(a),
                         telemetry.normalize_failure_report(b))


class FailureSignatureTests(unittest.TestCase):
    def test_no_report_yields_none_none(self):
        self.assertEqual(telemetry.failure_signature(None), (None, None))
        self.assertEqual(telemetry.failure_signature(""), (None, None))

    def test_hash_is_a_stable_sha256_hex_digest(self):
        normalized, digest = telemetry.failure_signature("boom at line 5")
        self.assertEqual(normalized, "boom at line 0")
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertEqual(telemetry.failure_signature("boom at line 5")[1], digest)

    def test_reports_differing_only_in_digits_and_ansi_hash_identically(self):
        first = "\x1b[31mFAILED\x1b[0m tests/test_x.py:12 (0.5s)"
        second = "\x1b[31mFAILED\x1b[0m tests/test_x.py:99 (3.1s)"
        _, hash1 = telemetry.failure_signature(first)
        _, hash2 = telemetry.failure_signature(second)
        self.assertEqual(hash1, hash2)

    def test_genuinely_different_failures_hash_differently(self):
        _, hash1 = telemetry.failure_signature("AssertionError: expected 1 got 2")
        _, hash2 = telemetry.failure_signature("TypeError: cannot concatenate")
        self.assertNotEqual(hash1, hash2)


class SimilarityTests(unittest.TestCase):
    def test_none_when_previous_is_missing(self):
        self.assertIsNone(telemetry.similarity(None, "some report"))

    def test_none_when_current_is_missing(self):
        self.assertIsNone(telemetry.similarity("some report", None))

    def test_none_when_both_missing(self):
        self.assertIsNone(telemetry.similarity(None, None))

    def test_identical_text_scores_1_0(self):
        self.assertEqual(telemetry.similarity("same failure text", "same failure text"), 1.0)

    def test_result_is_within_bounds(self):
        score = telemetry.similarity("assertion error in foo", "type error in bar baz")
        self.assertGreaterEqual(score, 0.0)
        self.assertLessEqual(score, 1.0)

    def test_very_different_text_scores_below_1(self):
        score = telemetry.similarity("completely unrelated alpha", "totally different beta")
        self.assertLess(score, 1.0)

    def test_caps_comparison_to_the_last_20000_characters(self):
        # A shared 20,000-char tail with wildly different heads still scores 1.0.
        tail = "shared tail content " * 1000
        a = "a" * 30000 + tail
        b = "b" * 30000 + tail
        self.assertEqual(telemetry.similarity(a, b), 1.0)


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
            telemetry.begin_run(settings)
            slug = telemetry.project_slug(settings.project_dir)
            slug_dir = root / slug

            # Route to a spec-scoped events.jsonl that has never been created
            # (begin_run's own run_start event only ever touches _runs/).
            telemetry.set_spec_context("S-004", "deadbeef")
            spec_events_path = slug_dir / "S-004" / telemetry.current_run_id() / "events.jsonl"

            # chmod the project-slug dir itself (not an ancestor): it already
            # exists, so this is the first directory whose write permission
            # actually gates creating the new `S-004/<run-id>/` subtree.
            slug_dir.chmod(0o500)  # read+execute only: no new entries inside it
            try:
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    telemetry.emit("agent_call")  # must not raise
                    telemetry.emit("gate_run")  # must not add a 2nd warning
            finally:
                slug_dir.chmod(stat.S_IRWXU)

            self.assertFalse(spec_events_path.exists())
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


_SNAPSHOT_KEYS = {
    "harness_version", "python_version", "platform", "driver",
    "review_model", "coding_model", "review_panel", "review_enabled",
    "structure_gate_enabled", "max_attempts", "agent_timeout",
    "gate_timeout", "max_failure_chars", "stack", "gates",
    "project_dir", "project_slug", "state_dir", "debug",
    "debug_confirm", "telemetry_dir", "run_id",
}

# `begin_run` adds `gates_by_spec` on top of the plain `settings_snapshot()`
# shape when it writes `run.json`/the run-level `settings.json`.
_RUN_SNAPSHOT_KEYS = _SNAPSHOT_KEYS | {"gates_by_spec"}


class SettingsSnapshotTests(unittest.TestCase):
    def setUp(self):
        telemetry.reset_for_tests()
        self.addCleanup(telemetry.reset_for_tests)

    def test_snapshot_has_exactly_the_documented_keys(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            settings = _settings(Path(d) / "project", Path(d) / "telemetry")
            telemetry.begin_run(settings)
            snap = telemetry.settings_snapshot(
                settings, gates=["pytest"], stack="python", review_panel=3)

        self.assertEqual(set(snap), _SNAPSHOT_KEYS)

    def test_snapshot_uses_the_per_spec_gates_stack_and_panel(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            settings = _settings(Path(d) / "project", Path(d) / "telemetry")
            telemetry.begin_run(settings)
            snap = telemetry.settings_snapshot(
                settings, gates=["pytest", "ruff check"], stack="python",
                review_panel=3)

        self.assertEqual(snap["gates"], ["pytest", "ruff check"])
        self.assertEqual(snap["stack"], "python")
        self.assertEqual(snap["review_panel"], 3)
        self.assertEqual(snap["review_model"], settings.model)
        self.assertEqual(snap["coding_model"], settings.coding_model)
        self.assertEqual(snap["project_dir"], str(Path(settings.project_dir).resolve()))
        self.assertTrue(Path(snap["project_dir"]).is_absolute())
        self.assertEqual(snap["run_id"], telemetry.current_run_id())

    def test_snapshot_is_credential_free(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d, \
             patch.dict("os.environ", {
                 "HARNESS_TELEGRAM_TOKEN": "super-secret-token",
                 "HARNESS_TELEGRAM_CHAT_ID": "chat-id-98765",
             }):
            settings = _settings(Path(d) / "project", Path(d) / "telemetry")
            telemetry.begin_run(settings)
            snap = telemetry.settings_snapshot(
                settings, gates=[], stack="python", review_panel=1)

        blob = json.dumps(snap)
        self.assertNotIn("super-secret-token", blob)
        self.assertNotIn("chat-id-98765", blob)
        self.assertNotIn("telegram", blob.lower())


class FinalizeSpecBundleTests(unittest.TestCase):
    def setUp(self):
        telemetry.reset_for_tests()
        self.addCleanup(telemetry.reset_for_tests)

    def _spec(self, tmp: Path, spec_id: str = "S-1", title: str = "Do a thing",
             text: str | None = None) -> Spec:
        text = text if text is not None else f"## Goal\n\n{spec_id} body text.\n"
        path = tmp / f"{spec_id}.md"
        path.write_text(text, encoding="utf-8")
        return Spec(id=spec_id, title=title, verify=None, body=text, path=path,
                   content_hash="hash-" + spec_id)

    def test_noop_before_begin_run(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            spec = self._spec(tmp)
            settings = _settings(tmp / "project", tmp / "telemetry")
            telemetry.finalize_spec_bundle(
                spec, {"status": "passed"}, tmp / "logs", settings,
                gates=[], stack="python", review_panel=1)
            self.assertFalse((tmp / "telemetry").exists())

    def test_bundle_contains_logs_spec_state_and_settings(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            telemetry_dir = tmp / "telemetry"
            project_dir = tmp / "project"
            settings = _settings(project_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)

            spec = self._spec(tmp)
            log_base = tmp / "logs" / spec.id / "run1"
            log_base.mkdir(parents=True)
            (log_base / "attempt-1.claude.log").write_text("coder log", encoding="utf-8")
            (log_base / "attempt-1.diff").write_text("diff", encoding="utf-8")

            rec = {"status": "passed", "attempts": 1, "commit": "abc123",
                  "content_hash": spec.content_hash,
                  "attempts_log": [{"attempt": 1, "ok": True}]}

            telemetry.finalize_spec_bundle(
                spec, rec, log_base, settings,
                gates=["pytest"], stack="python", review_panel=2)

            bundle = telemetry_dir / slug / spec.id / run_id
            self.assertEqual((bundle / "logs" / "attempt-1.claude.log").read_text(encoding="utf-8"),
                            "coder log")
            self.assertEqual((bundle / "logs" / "attempt-1.diff").read_text(encoding="utf-8"),
                            "diff")
            self.assertEqual((bundle / "spec.md").read_bytes(), spec.path.read_bytes())

            state_record = json.loads((bundle / "state-record.json").read_text(encoding="utf-8"))
            self.assertEqual(state_record, rec)

            settings_json = json.loads((bundle / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(set(settings_json), _SNAPSHOT_KEYS)
            self.assertEqual(settings_json["gates"], ["pytest"])
            self.assertEqual(settings_json["stack"], "python")
            self.assertEqual(settings_json["review_panel"], 2)
            self.assertNotIn("telegram", json.dumps(settings_json).lower())

    def test_missing_log_base_is_skipped_without_error(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            telemetry_dir = tmp / "telemetry"
            project_dir = tmp / "project"
            settings = _settings(project_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)

            spec = self._spec(tmp)
            rec = {"status": "in_progress"}

            telemetry.finalize_spec_bundle(
                spec, rec, tmp / "does-not-exist", settings,
                gates=[], stack="python", review_panel=1)

            bundle = telemetry_dir / slug / spec.id / run_id
            self.assertFalse((bundle / "logs").exists())
            self.assertTrue((bundle / "spec.md").exists())
            self.assertTrue((bundle / "state-record.json").exists())
            self.assertTrue((bundle / "settings.json").exists())

    def test_rerun_overwrites_snapshot_files_and_recopies_logs(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            telemetry_dir = tmp / "telemetry"
            project_dir = tmp / "project"
            settings = _settings(project_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)

            spec = self._spec(tmp)
            log_base = tmp / "logs" / spec.id / "run1"
            log_base.mkdir(parents=True)
            (log_base / "attempt-1.claude.log").write_text("first", encoding="utf-8")

            telemetry.finalize_spec_bundle(
                spec, {"status": "failed", "attempts": 1}, log_base, settings,
                gates=["pytest"], stack="python", review_panel=1)

            # Attempt 2: a new log file appears, and the record now says "passed".
            (log_base / "attempt-2.claude.log").write_text("second", encoding="utf-8")
            telemetry.finalize_spec_bundle(
                spec, {"status": "passed", "attempts": 2}, log_base, settings,
                gates=["pytest"], stack="python", review_panel=1)

            bundle = telemetry_dir / slug / spec.id / run_id
            self.assertEqual(
                (bundle / "logs" / "attempt-1.claude.log").read_text(encoding="utf-8"), "first")
            self.assertEqual(
                (bundle / "logs" / "attempt-2.claude.log").read_text(encoding="utf-8"), "second")
            state_record = json.loads((bundle / "state-record.json").read_text(encoding="utf-8"))
            self.assertEqual(state_record, {"status": "passed", "attempts": 2})

    def test_new_run_id_never_touches_an_earlier_runs_bundle(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            telemetry_dir = tmp / "telemetry"
            project_dir = tmp / "project"
            settings = _settings(project_dir, telemetry_dir)

            run_id_1 = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)
            spec = self._spec(tmp)
            telemetry.finalize_spec_bundle(
                spec, {"status": "passed"}, tmp / "no-logs", settings,
                gates=[], stack="python", review_panel=1)

            run_id_2 = telemetry.begin_run(settings)
            self.assertNotEqual(run_id_1, run_id_2)
            telemetry.finalize_spec_bundle(
                spec, {"status": "failed"}, tmp / "no-logs", settings,
                gates=[], stack="python", review_panel=1)

            first_record = json.loads(
                (telemetry_dir / slug / spec.id / run_id_1 / "state-record.json")
                .read_text(encoding="utf-8"))
            second_record = json.loads(
                (telemetry_dir / slug / spec.id / run_id_2 / "state-record.json")
                .read_text(encoding="utf-8"))
            self.assertEqual(first_record["status"], "passed")
            self.assertEqual(second_record["status"], "failed")

    def test_oserror_while_copying_logs_prints_one_warning_and_does_not_raise(self):
        import contextlib
        import io
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            settings = _settings(tmp / "project", tmp / "telemetry")
            telemetry.begin_run(settings)
            spec = self._spec(tmp)
            log_base = tmp / "logs"
            log_base.mkdir()
            (log_base / "attempt-1.claude.log").write_text("x", encoding="utf-8")

            stderr = io.StringIO()
            with patch.object(telemetry.shutil, "copytree", side_effect=OSError("boom")), \
                 contextlib.redirect_stderr(stderr):
                telemetry.finalize_spec_bundle(  # must not raise
                    spec, {"status": "passed"}, log_base, settings,
                    gates=[], stack="python", review_panel=1)
                telemetry.finalize_spec_bundle(  # must not add a 2nd warning
                    spec, {"status": "passed"}, log_base, settings,
                    gates=[], stack="python", review_panel=1)

            warnings = [line for line in stderr.getvalue().splitlines()
                       if line.startswith("[telemetry]")]
            self.assertEqual(len(warnings), 1)


class AppendIndexTests(unittest.TestCase):
    def setUp(self):
        telemetry.reset_for_tests()
        self.addCleanup(telemetry.reset_for_tests)

    def _spec(self, tmp: Path, spec_id: str = "S-1", title: str = "Do a thing") -> Spec:
        path = tmp / f"{spec_id}.md"
        path.write_text(f"## Goal\n\n{spec_id}.\n", encoding="utf-8")
        return Spec(id=spec_id, title=title, verify=None, body="", path=path,
                   content_hash="hash-" + spec_id)

    def test_noop_before_begin_run(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            spec = self._spec(tmp)
            settings = _settings(tmp / "project", tmp / "telemetry")
            telemetry.append_index(spec, {"status": "passed"}, settings)
            self.assertFalse((tmp / "telemetry" / "index.jsonl").exists())

    def test_appended_line_has_exactly_the_documented_keys(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            telemetry_dir = tmp / "telemetry"
            project_dir = tmp / "project"
            settings = _settings(project_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings)
            slug = telemetry.project_slug(project_dir)
            spec = self._spec(tmp)
            rec = {"status": "passed", "attempts": 2, "commit": "deadbeef"}

            telemetry.append_index(spec, rec, settings)

            lines = (telemetry_dir / "index.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            entry = json.loads(lines[0])
            expected_keys = {
                "timestamp", "run_id", "project_slug", "project_dir", "spec_id",
                "spec_title", "status", "attempts", "commit_sha",
                "harness_version", "bundle_path",
            }
            self.assertEqual(set(entry), expected_keys)
            self.assertEqual(entry["run_id"], run_id)
            self.assertEqual(entry["project_slug"], slug)
            self.assertEqual(entry["project_dir"], str(project_dir.resolve()))
            self.assertEqual(entry["spec_id"], spec.id)
            self.assertEqual(entry["spec_title"], spec.title)
            self.assertEqual(entry["status"], "passed")
            self.assertEqual(entry["attempts"], 2)
            self.assertEqual(entry["commit_sha"], "deadbeef")
            self.assertEqual(entry["bundle_path"], f"{slug}/{spec.id}/{run_id}")

    def test_two_specs_append_two_lines(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            telemetry_dir = tmp / "telemetry"
            project_dir = tmp / "project"
            settings = _settings(project_dir, telemetry_dir)
            telemetry.begin_run(settings)
            spec1 = self._spec(tmp, "S-1")
            spec2 = self._spec(tmp, "S-2")

            telemetry.append_index(spec1, {"status": "passed"}, settings)
            telemetry.append_index(spec2, {"status": "failed"}, settings)

            lines = (telemetry_dir / "index.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            entries = [json.loads(line) for line in lines]
            self.assertEqual({e["spec_id"] for e in entries}, {"S-1", "S-2"})

    def test_two_projects_append_two_lines_with_different_slugs(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            telemetry_dir = tmp / "telemetry"

            settings_a = _settings(tmp / "project-a", telemetry_dir)
            telemetry.begin_run(settings_a)
            slug_a = telemetry.project_slug(tmp / "project-a")
            telemetry.append_index(self._spec(tmp, "S-1"), {"status": "passed"}, settings_a)

            settings_b = _settings(tmp / "project-b", telemetry_dir)
            telemetry.begin_run(settings_b)
            slug_b = telemetry.project_slug(tmp / "project-b")
            telemetry.append_index(self._spec(tmp, "S-1"), {"status": "passed"}, settings_b)

            lines = (telemetry_dir / "index.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            entries = [json.loads(line) for line in lines]
            self.assertNotEqual(slug_a, slug_b)
            self.assertEqual({e["project_slug"] for e in entries}, {slug_a, slug_b})

    def test_serialization_failure_prints_one_warning_and_does_not_raise(self):
        import contextlib
        import io
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            settings = _settings(tmp / "project", tmp / "telemetry")
            telemetry.begin_run(settings)
            spec = self._spec(tmp)

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                telemetry.append_index(  # must not raise
                    spec, {"status": object()}, settings)

            warnings = [line for line in stderr.getvalue().splitlines()
                       if line.startswith("[telemetry]")]
            self.assertEqual(len(warnings), 1)
            self.assertFalse((tmp / "telemetry" / "index.jsonl").exists())


class RedactArgvTests(unittest.TestCase):
    def test_space_separated_token_value_is_redacted(self):
        argv = ["harness", "--telegram-token", "sekrit", "--specs", "foo"]
        self.assertEqual(
            telemetry.redact_argv(argv),
            ["harness", "--telegram-token", "<redacted>", "--specs", "foo"])

    def test_space_separated_chat_id_value_is_redacted(self):
        argv = ["harness", "--telegram-chat-id", "12345"]
        self.assertEqual(
            telemetry.redact_argv(argv),
            ["harness", "--telegram-chat-id", "<redacted>"])

    def test_equals_separated_value_is_redacted(self):
        argv = ["harness", "--telegram-token=sekrit", "--telegram-chat-id=12345"]
        self.assertEqual(
            telemetry.redact_argv(argv),
            ["harness", "--telegram-token=<redacted>", "--telegram-chat-id=<redacted>"])

    def test_unrelated_args_are_untouched(self):
        argv = ["harness", "--specs", "foo", "--debug"]
        self.assertEqual(telemetry.redact_argv(argv), argv)

    def test_flag_with_no_following_value_leaves_nothing_to_redact(self):
        argv = ["harness", "--telegram-token"]
        self.assertEqual(telemetry.redact_argv(argv), argv)


class RunJsonTests(unittest.TestCase):
    def setUp(self):
        telemetry.reset_for_tests()
        self.addCleanup(telemetry.reset_for_tests)

    def _spec(self, tmp: Path, spec_id: str = "S-1", title: str = "Do a thing") -> Spec:
        path = tmp / f"{spec_id}.md"
        path.write_text(f"## Goal\n\n{spec_id}.\n", encoding="utf-8")
        return Spec(id=spec_id, title=title, verify=None, body="", path=path,
                   content_hash="hash-" + spec_id)

    def test_run_json_shape_after_begin_run(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            telemetry_dir = tmp / "telemetry"
            project_dir = tmp / "project"
            settings = _settings(project_dir, telemetry_dir)
            specs = [self._spec(tmp, "S-1"), self._spec(tmp, "S-2")]
            argv = ["harness", "--telegram-token", "sekrit-tok",
                   "--telegram-chat-id", "chat-99", "--specs", str(settings.specs)]

            run_id = telemetry.begin_run(settings, specs, gates=["pytest"],
                                         stack="python", argv=argv)
            slug = telemetry.project_slug(project_dir)
            run_json_path = telemetry_dir / slug / "_runs" / run_id / "run.json"

            data = json.loads(run_json_path.read_text(encoding="utf-8"))
            self.assertEqual(set(data), {
                "run_id", "started_at", "argv", "cwd", "specs_path",
                "planned_spec_ids", "settings", "ended_at", "exit_code",
                "duration_s",
            })
            self.assertEqual(data["run_id"], run_id)
            self.assertEqual(data["planned_spec_ids"], ["S-1", "S-2"])
            self.assertEqual(data["specs_path"], str(settings.specs))
            self.assertIsNone(data["ended_at"])
            self.assertIsNone(data["exit_code"])
            self.assertIsNone(data["duration_s"])
            self.assertEqual(set(data["settings"]), _RUN_SNAPSHOT_KEYS)
            self.assertEqual(data["settings"]["gates"], ["pytest"])
            self.assertEqual(data["settings"]["gates_by_spec"],
                             {"S-1": ["pytest"], "S-2": ["pytest"]})

            blob = json.dumps(data)
            self.assertNotIn("sekrit-tok", blob)
            self.assertNotIn("chat-99", blob)
            self.assertEqual(
                data["argv"],
                ["harness", "--telegram-token", "<redacted>",
                 "--telegram-chat-id", "<redacted>", "--specs", str(settings.specs)])

    def test_end_run_fills_exit_code_and_duration(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            telemetry_dir = tmp / "telemetry"
            project_dir = tmp / "project"
            settings = _settings(project_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings, [], gates=[], stack="auto")
            slug = telemetry.project_slug(project_dir)
            run_json_path = telemetry_dir / slug / "_runs" / run_id / "run.json"

            telemetry.end_run(0)

            data = json.loads(run_json_path.read_text(encoding="utf-8"))
            self.assertIsNotNone(data["ended_at"])
            self.assertEqual(data["exit_code"], 0)
            self.assertIsInstance(data["duration_s"], float)
            self.assertGreaterEqual(data["duration_s"], 0.0)


class GatesBySpecTests(unittest.TestCase):
    """Spec S-021: `run.json`'s settings snapshot records, per planned spec,
    the gate list that spec will actually run -- its own `verify:` override
    where it has one, the run-wide default otherwise -- alongside the
    run-wide default itself under the unchanged `gates` key."""

    def setUp(self):
        telemetry.reset_for_tests()
        self.addCleanup(telemetry.reset_for_tests)

    def _spec(self, tmp: Path, spec_id: str, verify: list[str] | None) -> Spec:
        path = tmp / f"{spec_id}.md"
        path.write_text(f"## Goal\n\n{spec_id}.\n", encoding="utf-8")
        return Spec(id=spec_id, title="Do a thing", verify=verify, body="",
                   path=path, content_hash="hash-" + spec_id)

    def _run_settings(self, run_id, telemetry_dir, project_dir) -> dict:
        slug = telemetry.project_slug(project_dir)
        run_json_path = telemetry_dir / slug / "_runs" / run_id / "run.json"
        return json.loads(run_json_path.read_text(encoding="utf-8"))["settings"]

    def test_overriding_and_non_overriding_specs_get_their_own_gates(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            telemetry_dir = tmp / "telemetry"
            project_dir = tmp / "project"
            settings = _settings(project_dir, telemetry_dir)
            specs = [
                self._spec(tmp, "S-1", verify=None),
                self._spec(tmp, "S-2", verify=["mvn -B verify"]),
                self._spec(tmp, "S-3", verify=["pytest", "ruff check"]),
            ]

            run_id = telemetry.begin_run(settings, specs, gates=["pytest"],
                                         stack="python")
            snap = self._run_settings(run_id, telemetry_dir, project_dir)

            self.assertEqual(snap["gates"], ["pytest"])
            self.assertEqual(snap["gates_by_spec"], {
                "S-1": ["pytest"],
                "S-2": ["mvn -B verify"],
                "S-3": ["pytest", "ruff check"],
            })

    def test_run_with_no_overrides_records_the_default_for_every_spec(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            telemetry_dir = tmp / "telemetry"
            project_dir = tmp / "project"
            settings = _settings(project_dir, telemetry_dir)
            specs = [
                self._spec(tmp, "S-1", verify=None),
                self._spec(tmp, "S-2", verify=None),
            ]

            run_id = telemetry.begin_run(settings, specs, gates=["pytest"],
                                         stack="python")
            snap = self._run_settings(run_id, telemetry_dir, project_dir)

            self.assertEqual(snap["gates_by_spec"],
                             {"S-1": ["pytest"], "S-2": ["pytest"]})

    def test_no_planned_specs_records_an_empty_mapping(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            telemetry_dir = tmp / "telemetry"
            project_dir = tmp / "project"
            settings = _settings(project_dir, telemetry_dir)

            run_id = telemetry.begin_run(settings, [], gates=["pytest"],
                                         stack="python")
            snap = self._run_settings(run_id, telemetry_dir, project_dir)

            self.assertEqual(snap["gates_by_spec"], {})
            self.assertEqual(snap["gates"], ["pytest"])


class RunLevelSettingsAndStartEventTests(unittest.TestCase):
    """Spec S-020: `begin_run` writes `_runs/<run_id>/settings.json` (the same
    snapshot `run.json` embeds) and emits a `run_start` event into the
    run-level `events.jsonl`, while invocations that never call `begin_run`
    (dry run, `--list`) write neither file."""

    def setUp(self):
        telemetry.reset_for_tests()
        self.addCleanup(telemetry.reset_for_tests)

    def _spec(self, tmp: Path, spec_id: str = "S-1", title: str = "Do a thing") -> Spec:
        path = tmp / f"{spec_id}.md"
        path.write_text(f"## Goal\n\n{spec_id}.\n", encoding="utf-8")
        return Spec(id=spec_id, title=title, verify=None, body="", path=path,
                   content_hash="hash-" + spec_id)

    def test_settings_json_matches_the_snapshot_embedded_in_run_json(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            telemetry_dir = tmp / "telemetry"
            project_dir = tmp / "project"
            settings = _settings(project_dir, telemetry_dir)
            specs = [self._spec(tmp, "S-1"), self._spec(tmp, "S-2")]

            run_id = telemetry.begin_run(settings, specs, gates=["pytest"],
                                         stack="python")
            slug = telemetry.project_slug(project_dir)
            run_dir = telemetry_dir / slug / "_runs" / run_id

            run_json = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
            settings_json = json.loads((run_dir / "settings.json").read_text(encoding="utf-8"))

            self.assertEqual(set(settings_json), _RUN_SNAPSHOT_KEYS)
            self.assertEqual(settings_json, run_json["settings"])

    def test_begin_run_emits_a_run_start_event_into_the_run_scoped_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            telemetry_dir = tmp / "telemetry"
            project_dir = tmp / "project"
            settings = _settings(project_dir, telemetry_dir)
            specs = [self._spec(tmp, "S-1"), self._spec(tmp, "S-2")]
            argv = ["harness", "--telegram-token", "sekrit-tok", "--specs",
                   str(settings.specs)]

            run_id = telemetry.begin_run(settings, specs, gates=["pytest"],
                                         stack="python", argv=argv)
            slug = telemetry.project_slug(project_dir)

            events_path = telemetry_dir / slug / "_runs" / run_id / "events.jsonl"
            events = [json.loads(line) for line in
                     events_path.read_text(encoding="utf-8").splitlines()]
            run_start_events = [e for e in events if e["event_type"] == "run_start"]

            self.assertEqual(len(run_start_events), 1)
            event = run_start_events[0]
            self.assertEqual(event["run_id"], run_id)
            self.assertIsNone(event["spec_id"])
            self.assertEqual(event["planned_spec_ids"], ["S-1", "S-2"])
            self.assertEqual(event["specs_path"], str(settings.specs))
            self.assertNotIn("sekrit-tok", json.dumps(event))
            self.assertIn("<redacted>", event["argv"])

            for spec in specs:
                spec_events_path = telemetry_dir / slug / spec.id / run_id / "events.jsonl"
                self.assertFalse(spec_events_path.exists())

    def test_no_begin_run_call_writes_neither_settings_json_nor_events_jsonl(self):
        """Stands in for a dry run / `--list` invocation, which never calls
        `begin_run` -- telemetry must stay fully inactive."""
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            telemetry_dir = Path(d) / "telemetry"
            with patch.dict("os.environ", {"HARNESS_TELEMETRY_DIR": str(telemetry_dir)},
                            clear=True):
                telemetry.emit("agent_call", foo="bar")

            self.assertFalse(telemetry_dir.exists())


class RunGuardCrashTests(unittest.TestCase):
    def setUp(self):
        telemetry.reset_for_tests()
        self.addCleanup(telemetry.reset_for_tests)

    def _spec(self, tmp: Path, spec_id: str = "S-1", title: str = "Do a thing") -> Spec:
        path = tmp / f"{spec_id}.md"
        path.write_text(f"## Goal\n\n{spec_id}.\n", encoding="utf-8")
        return Spec(id=spec_id, title=title, verify=None, body="", path=path,
                   content_hash="hash-" + spec_id)

    def test_runtime_error_inside_spec_context_writes_crash_json_and_event(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            telemetry_dir = tmp / "telemetry"
            project_dir = tmp / "project"
            settings = _settings(project_dir, telemetry_dir)
            spec = self._spec(tmp)
            run_id = telemetry.begin_run(settings, [spec], gates=[], stack="auto")
            slug = telemetry.project_slug(project_dir)

            telemetry.set_spec_context(spec.id, spec.content_hash)
            telemetry.set_attempt(2)
            telemetry.emit("agent_call", stage="coder")

            with self.assertRaises(RuntimeError):
                with telemetry.run_guard():
                    raise RuntimeError("boom")

            crash_path = telemetry_dir / slug / "_runs" / run_id / "crash.json"
            crash = json.loads(crash_path.read_text(encoding="utf-8"))
            self.assertEqual(crash["exception_type"], "RuntimeError")
            self.assertEqual(crash["message"], "boom")
            self.assertIn("RuntimeError: boom", crash["traceback"])
            self.assertIn("Traceback (most recent call last)", crash["traceback"])
            self.assertFalse(crash["interrupted"])
            self.assertEqual(crash["spec_id"], spec.id)
            self.assertEqual(crash["attempt"], 2)
            self.assertEqual(crash["last_stage"], "coder")

            events_path = telemetry_dir / slug / spec.id / run_id / "events.jsonl"
            events = [json.loads(line) for line in
                     events_path.read_text(encoding="utf-8").splitlines()]
            crash_events = [e for e in events if e["event_type"] == "run_crash"]
            self.assertEqual(len(crash_events), 1)
            event = crash_events[0]
            self.assertEqual(event["exception_type"], "RuntimeError")
            self.assertEqual(event["message"], "boom")
            self.assertFalse(event["interrupted"])
            self.assertEqual(event["spec_id"], spec.id)
            self.assertEqual(event["attempt"], 2)
            self.assertEqual(event["last_stage"], "coder")
            self.assertNotIn("traceback", event)

            run_json = json.loads(
                (telemetry_dir / slug / "_runs" / run_id / "run.json")
                .read_text(encoding="utf-8"))
            self.assertIsNone(run_json["exit_code"])
            self.assertIsNotNone(run_json["ended_at"])

    def test_keyboard_interrupt_is_marked_interrupted(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            telemetry_dir = tmp / "telemetry"
            project_dir = tmp / "project"
            settings = _settings(project_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings, [], gates=[], stack="auto")
            slug = telemetry.project_slug(project_dir)

            with self.assertRaises(KeyboardInterrupt):
                with telemetry.run_guard():
                    raise KeyboardInterrupt()

            crash_path = telemetry_dir / slug / "_runs" / run_id / "crash.json"
            crash = json.loads(crash_path.read_text(encoding="utf-8"))
            self.assertEqual(crash["exception_type"], "KeyboardInterrupt")
            self.assertTrue(crash["interrupted"])

    def test_system_exit_passes_through_untouched(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            telemetry_dir = tmp / "telemetry"
            project_dir = tmp / "project"
            settings = _settings(project_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings, [], gates=[], stack="auto")
            slug = telemetry.project_slug(project_dir)

            with self.assertRaises(SystemExit):
                with telemetry.run_guard():
                    raise SystemExit(2)

            crash_path = telemetry_dir / slug / "_runs" / run_id / "crash.json"
            self.assertFalse(crash_path.exists())

    def test_crash_write_failure_does_not_mask_the_original_exception(self):
        import stat
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            telemetry_dir = tmp / "telemetry"
            project_dir = tmp / "project"
            settings = _settings(project_dir, telemetry_dir)
            run_id = telemetry.begin_run(settings, [], gates=[], stack="auto")
            slug = telemetry.project_slug(project_dir)
            run_dir = telemetry_dir / slug / "_runs" / run_id
            run_dir.chmod(0o500)
            try:
                with self.assertRaises(RuntimeError):
                    with telemetry.run_guard():
                        raise RuntimeError("boom")
            finally:
                run_dir.chmod(stat.S_IRWXU)

            self.assertFalse((run_dir / "crash.json").exists())


if __name__ == "__main__":
    unittest.main()
