"""Unit tests for `harness_core.environment` -- stack profiles + gate lists.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import unittest
from pathlib import Path

from harness_core.environment import resolve_profile


class PythonCoverageGateTests(unittest.TestCase):
    def test_gates_unchanged_when_min_coverage_off(self):
        profile = resolve_profile(Path("/tmp"), "python")
        self.assertEqual(profile.gates(Path("/tmp"), "auto", 0),
                        ["ruff check .", "pytest"])

    def test_gates_include_coverage_threshold_when_min_coverage_set(self):
        profile = resolve_profile(Path("/tmp"), "python")
        gates = profile.gates(Path("/tmp"), "auto", 80)
        self.assertIn("pytest --cov --cov-fail-under=80", gates)
        self.assertNotIn("pytest", gates)


class NodeCoverageGateTests(unittest.TestCase):
    def test_gates_unchanged_when_min_coverage_off(self):
        profile = resolve_profile(Path("/tmp"), "node")
        gates = profile.gates(Path("/tmp"), "npm", 0)
        self.assertEqual(gates, ["npm run lint", "npm run test", "npm run build"])

    def test_gates_include_coverage_gate_when_min_coverage_set(self):
        profile = resolve_profile(Path("/tmp"), "node")
        gates = profile.gates(Path("/tmp"), "npm", 90)
        self.assertTrue(any("--check-coverage" in g and "90" in g for g in gates))


if __name__ == "__main__":
    unittest.main()
