"""Environment detection: stack profile + default verification gates.

The harness's only real stack dependency is *"what commands prove a spec is
done"* -- and that is just a list of shell strings. This module turns a
project directory into a sensible *default* list of those commands by detecting
the stack from marker files (``package.json`` -> node, ``Cargo.toml`` -> rust,
``go.mod`` -> go, ...).

The result is only a default. The final gates for a spec are resolved in
``runner.resolve_gates`` with this precedence (highest first):

    per-spec ``verify:`` frontmatter  >  --verify / HARNESS_VERIFY  >
    auto-detected profile  >  generic fallback (no gates)

So a common stack runs with zero configuration, and anything exotic is one
``HARNESS_VERIFY=...`` line in ``.env`` away -- no code change required.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional


# --------------------------------------------------------------------------- #
# node package-manager detection (one profile's internal detail)
# --------------------------------------------------------------------------- #

def detect_package_manager(project_dir: Path) -> str:
    """Pick a JS package manager from the lockfile (npm if none found)."""
    lockfiles = {
        "pnpm-lock.yaml": "pnpm",
        "yarn.lock": "yarn",
        "bun.lockb": "bun",
        "package-lock.json": "npm",
    }
    for lockfile, pm in lockfiles.items():
        if (project_dir / lockfile).exists():
            return pm
    return "npm"


def _node_has_typecheck_script(project_dir: Path) -> bool:
    """True if package.json defines a ``typecheck`` script to run."""
    package_json = project_dir / "package.json"
    if not package_json.exists():
        return False
    try:
        data = json.loads(package_json.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return False
    return "typecheck" in data.get("scripts", {})


def _node_has_structure_check_config(project_dir: Path) -> bool:
    """True if a dependency-cruiser config is present at the project root."""
    return any((project_dir / name).exists()
               for name in (".dependency-cruiser.js", ".dependency-cruiser.json"))


def _node_gates(project_dir: Path, pm: str, min_coverage: int = 0) -> List[str]:
    if pm in (None, "", "auto"):
        pm = detect_package_manager(project_dir)
    test_gate = (f"npx nyc --check-coverage --lines {min_coverage} {pm} run test"
                if min_coverage > 0 else f"{pm} run test")
    gates = [f"{pm} run lint"]
    if _node_has_typecheck_script(project_dir):
        gates.append(f"{pm} run typecheck")
    if _node_has_structure_check_config(project_dir):
        gates.append("npx depcruise --validate .")
    gates += [test_gate, f"{pm} run build"]
    return gates


def _python_type_check_command(project_dir: Path) -> Optional[str]:
    """Return the type-check command implied by whichever config marker is
    present (mypy.ini / pyrightconfig / a [tool.mypy] or [tool.pyright]
    section in pyproject.toml), or None if no type checker is configured.
    """
    if (project_dir / "mypy.ini").exists():
        return "mypy ."
    if any(project_dir.glob("pyrightconfig*.json")):
        return "pyright"
    pyproject = project_dir / "pyproject.toml"
    if pyproject.exists():
        try:
            text = pyproject.read_text(encoding="utf-8")
        except OSError:
            text = ""
        if "[tool.mypy]" in text:
            return "mypy ."
        if "[tool.pyright]" in text:
            return "pyright"
    return None


def _python_has_structure_check_config(project_dir: Path) -> bool:
    """True if an import-linter config is present (``.importlinter`` or a
    ``[tool.importlinter]`` section in ``pyproject.toml``).
    """
    if (project_dir / ".importlinter").exists():
        return True
    pyproject = project_dir / "pyproject.toml"
    if pyproject.exists():
        try:
            text = pyproject.read_text(encoding="utf-8")
        except OSError:
            text = ""
        if "[tool.importlinter]" in text:
            return True
    return False


def _python_gates(project_dir: Path, pm: str, min_coverage: int = 0) -> List[str]:
    test_gate = (f"pytest --cov --cov-fail-under={min_coverage}"
                if min_coverage > 0 else "pytest")
    gates = ["ruff check ."]
    type_check = _python_type_check_command(project_dir)
    if type_check:
        gates.append(type_check)
    if _python_has_structure_check_config(project_dir):
        gates.append("lint-imports")
    gates.append(test_gate)
    return gates


# --------------------------------------------------------------------------- #
# Stack profiles
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Profile:
    """A stack: a name, the marker files that identify it, and its default
    gates. ``markers`` are matched with ``Path.glob`` (so ``*.csproj`` works).
    ``gates`` receives (project_dir, package_manager) and returns the commands.
    """
    name: str
    markers: tuple
    gates: Callable[[Path, str, int], List[str]]


# Ordered most-specific first. Language/ecosystem markers win over a bare
# Makefile, which is the last resort before the generic (no-gates) profile.
# `min_coverage` is only honored by the node/python gate builders; the rest
# accept and ignore it so every profile shares one call signature.
PROFILES = (
    Profile("node", ("package.json",), _node_gates),
    Profile("python", ("pyproject.toml", "setup.py", "setup.cfg"), _python_gates),
    Profile("rust", ("Cargo.toml",),
            lambda d, pm, min_coverage=0: ["cargo fmt --check",
                           "cargo clippy --all-targets -- -D warnings",
                           "cargo test", "cargo build"]),
    Profile("go", ("go.mod",),
            lambda d, pm, min_coverage=0: ["gofmt -l .", "go vet ./...",
                           "go test ./...", "go build ./..."]),
    Profile("dotnet", ("*.sln", "*.csproj", "*.fsproj"),
            lambda d, pm, min_coverage=0: ["dotnet build", "dotnet test"]),
    Profile("gradle", ("build.gradle", "build.gradle.kts"),
            lambda d, pm, min_coverage=0: ["./gradlew build", "./gradlew test"]),
    Profile("maven", ("pom.xml",), lambda d, pm, min_coverage=0: ["mvn -B verify"]),
    Profile("make", ("Makefile", "makefile", "GNUmakefile"),
            lambda d, pm, min_coverage=0: ["make lint", "make test"]),
)

GENERIC = Profile("generic", (), lambda d, pm, min_coverage=0: [])


def known_stacks() -> List[str]:
    """Profile names accepted by --stack / HARNESS_STACK (plus 'generic')."""
    return [p.name for p in PROFILES] + [GENERIC.name]


def _matches(project_dir: Path, profile: Profile) -> bool:
    return any(any(project_dir.glob(m)) for m in profile.markers)


def resolve_profile(project_dir: Path, stack: str = "auto") -> Profile:
    """Resolve a stack profile.

    ``stack`` forces a profile by name; ``"auto"`` (default) detects it from
    marker files. An unknown name or no detected match falls back to the
    generic (no default gates) profile.
    """
    stack = (stack or "auto").strip()
    if stack != "auto":
        return next((p for p in (*PROFILES, GENERIC) if p.name == stack), GENERIC)
    return next((p for p in PROFILES if _matches(project_dir, p)), GENERIC)
