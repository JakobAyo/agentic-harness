"""Unit tests for `harness_core.review` -- the acceptance-criteria reviewer.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from harness_core.config import DEFAULT_PERMISSION_MODE, DEFAULT_REVIEW_PERMISSION_MODE
from harness_core.review import review_acceptance
from harness_core.tasks import Task


class ReviewPermissionModeTests(unittest.TestCase):
    def test_reviewer_command_uses_read_only_mode_not_accept_edits(self):
        task = Task(id="T-000", title="dummy", verify=None, body="body",
                    path=Path("/tmp/dummy.md"), content_hash="deadbeef")
        fake_response = json.dumps({"result": "looks good\nVERDICT: PASS"})
        recorded_cmds: list[list[str]] = []

        def fake_run_capped(cmd, **kwargs):
            recorded_cmds.append(cmd)
            return 0, fake_response, "", False

        with patch("harness_core.claude.run_capped", side_effect=fake_run_capped):
            review_acceptance(
                task, Path("/tmp/project"), "claude-opus-4-8",
                DEFAULT_REVIEW_PERMISSION_MODE, "claude", Path("/tmp/log.txt"),
            )

        self.assertEqual(len(recorded_cmds), 1)
        cmd = recorded_cmds[0]
        self.assertIn("--permission-mode", cmd)
        mode_idx = cmd.index("--permission-mode") + 1
        self.assertEqual(cmd[mode_idx], DEFAULT_REVIEW_PERMISSION_MODE)
        self.assertNotIn(DEFAULT_PERMISSION_MODE, cmd)


if __name__ == "__main__":
    unittest.main()
