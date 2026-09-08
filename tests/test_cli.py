"""Unit tests for `harness_core.cli` -- run-crash telemetry wiring (S-010).

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import json
import sys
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


if __name__ == "__main__":
    unittest.main()
