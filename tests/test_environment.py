"""Unit tests for `harness_core.environment` -- stack profiles + gate lists.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import json
import tempfile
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


class PythonTypeCheckGateTests(unittest.TestCase):
    def test_no_type_check_gate_without_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = resolve_profile(Path(tmp), "python")
            self.assertEqual(profile.gates(Path(tmp), "auto", 0),
                            ["ruff check .", "pytest"])

    def test_type_check_gate_added_for_mypy_ini(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "mypy.ini").write_text("[mypy]\n")
            profile = resolve_profile(Path(tmp), "python")
            gates = profile.gates(Path(tmp), "auto", 0)
            self.assertIn("mypy .", gates)

    def test_type_check_gate_added_for_pyproject_mypy_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pyproject.toml").write_text("[tool.mypy]\nstrict = true\n")
            profile = resolve_profile(Path(tmp), "python")
            gates = profile.gates(Path(tmp), "auto", 0)
            self.assertIn("mypy .", gates)

    def test_type_check_gate_added_for_pyproject_pyright_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pyproject.toml").write_text("[tool.pyright]\n")
            profile = resolve_profile(Path(tmp), "python")
            gates = profile.gates(Path(tmp), "auto", 0)
            self.assertIn("pyright", gates)

    def test_type_check_gate_added_for_pyrightconfig(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pyrightconfig.json").write_text("{}")
            profile = resolve_profile(Path(tmp), "python")
            gates = profile.gates(Path(tmp), "auto", 0)
            self.assertIn("pyright", gates)


class PythonStructureCheckGateTests(unittest.TestCase):
    def test_no_structure_gate_without_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = resolve_profile(Path(tmp), "python")
            self.assertEqual(profile.gates(Path(tmp), "auto", 0),
                            ["ruff check .", "pytest"])

    def test_structure_gate_added_for_importlinter_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".importlinter").write_text("[importlinter]\n")
            profile = resolve_profile(Path(tmp), "python")
            gates = profile.gates(Path(tmp), "auto", 0)
            self.assertIn("lint-imports", gates)

    def test_structure_gate_added_for_pyproject_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pyproject.toml").write_text("[tool.importlinter]\n")
            profile = resolve_profile(Path(tmp), "python")
            gates = profile.gates(Path(tmp), "auto", 0)
            self.assertIn("lint-imports", gates)

    def test_structure_gate_does_not_replace_other_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".importlinter").write_text("[importlinter]\n")
            profile = resolve_profile(Path(tmp), "python")
            gates = profile.gates(Path(tmp), "auto", 0)
            self.assertEqual(gates, ["ruff check .", "lint-imports", "pytest"])


class NodeStructureCheckGateTests(unittest.TestCase):
    def test_no_structure_gate_without_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "package.json").write_text(json.dumps({"scripts": {}}))
            profile = resolve_profile(Path(tmp), "node")
            gates = profile.gates(Path(tmp), "npm", 0)
            self.assertEqual(gates, ["npm run lint", "npm run test", "npm run build"])

    def test_structure_gate_added_for_dependency_cruiser_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "package.json").write_text(json.dumps({"scripts": {}}))
            (Path(tmp) / ".dependency-cruiser.json").write_text("{}")
            profile = resolve_profile(Path(tmp), "node")
            gates = profile.gates(Path(tmp), "npm", 0)
            self.assertIn("npx depcruise --validate .", gates)


class NodeCoverageGateTests(unittest.TestCase):
    def test_gates_unchanged_when_min_coverage_off(self):
        profile = resolve_profile(Path("/tmp"), "node")
        gates = profile.gates(Path("/tmp"), "npm", 0)
        self.assertEqual(gates, ["npm run lint", "npm run test", "npm run build"])

    def test_gates_include_coverage_gate_when_min_coverage_set(self):
        profile = resolve_profile(Path("/tmp"), "node")
        gates = profile.gates(Path("/tmp"), "npm", 90)
        self.assertTrue(any("--check-coverage" in g and "90" in g for g in gates))


class NodeTypeCheckGateTests(unittest.TestCase):
    def test_no_type_check_gate_without_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "package.json").write_text(json.dumps({"scripts": {}}))
            profile = resolve_profile(Path(tmp), "node")
            gates = profile.gates(Path(tmp), "npm", 0)
            self.assertEqual(gates, ["npm run lint", "npm run test", "npm run build"])

    def test_type_check_gate_added_when_script_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "package.json").write_text(
                json.dumps({"scripts": {"typecheck": "tsc --noEmit"}}))
            profile = resolve_profile(Path(tmp), "node")
            gates = profile.gates(Path(tmp), "npm", 0)
            self.assertIn("npm run typecheck", gates)


if __name__ == "__main__":
    unittest.main()
