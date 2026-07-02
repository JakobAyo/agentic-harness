"""Unit tests for `harness_core.git.git_commit`.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness_core.git import git_commit


def _fake_run_capped(cmd, **kwargs):
    return 0, "committed", "", False


class SpecTrailerTests(unittest.TestCase):
    def test_prompt_includes_spec_trailer_for_task_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            captured = {}

            def fake_run_capped(cmd, **kwargs):
                captured["cmd"] = cmd
                return 0, "committed", "", False

            with patch("harness_core.git.run_capped", side_effect=fake_run_capped):
                git_commit(Path(tmp), "T-011 Record the driving spec id", "T-011")

            prompt = captured["cmd"][2]
            self.assertIn("Spec: T-011", prompt)

    def test_trailer_reflects_the_given_spec_id_not_hardcoded(self):
        with tempfile.TemporaryDirectory() as tmp:
            captured = {}

            def fake_run_capped(cmd, **kwargs):
                captured["cmd"] = cmd
                return 0, "committed", "", False

            with patch("harness_core.git.run_capped", side_effect=fake_run_capped):
                git_commit(Path(tmp), "some message", "T-042")

            prompt = captured["cmd"][2]
            self.assertIn("Spec: T-042", prompt)
            self.assertNotIn("Spec: T-011", prompt)


if __name__ == "__main__":
    unittest.main()
