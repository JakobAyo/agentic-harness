"""Deliver the harness's bundled agent skills into a project for discovery.

The coder/reviewer agents run headless with `cwd = project_dir`, and each
driver only auto-discovers skills under its own skills directory (`.claude`
for the claude driver, `.pi` for the pi driver -- see `harness_core.driver`).
This module copies the skills bundled in `harness_core/agent_skills/` into
that location so the spawned agents can load them on demand (progressive
disclosure) instead of having every methodology re-serialized into each
prompt.

Only the harness-owned skill directories are replaced; any other skills already
present in the target project are left untouched.
"""

from __future__ import annotations

import shutil
from pathlib import Path

# Bundled inside the package so it ships with the harness wherever it runs.
_SOURCE = Path(__file__).resolve().parent / "agent_skills"


def sync_agent_skills(project_dir: Path, skills_dir_name: str = ".claude") -> list[str]:
    """Copy each bundled skill into `<project_dir>/<skills_dir_name>/skills`.

    Idempotent: a harness-owned skill dir is replaced wholesale on every run so
    updates propagate, but sibling skills in the target are never removed.
    Returns the synced skill names.
    """
    if not _SOURCE.is_dir():
        return []

    dest_root = project_dir / skills_dir_name / "skills"
    synced: list[str] = []
    for skill_dir in sorted(p for p in _SOURCE.iterdir() if p.is_dir()):
        dest = dest_root / skill_dir.name
        shutil.rmtree(dest, ignore_errors=True)
        shutil.copytree(skill_dir, dest)
        synced.append(skill_dir.name)

    _exclude_from_git(project_dir, skills_dir_name, synced)
    return synced


def _exclude_from_git(project_dir: Path, skills_dir_name: str, names: list[str]) -> None:
    """Locally ignore the delivered skills so a spec commit never sweeps them
    in. Uses `.git/info/exclude` (not `.gitignore`) so the guard itself is not
    committed to the target repo. No-op outside a git work tree.
    """
    exclude = project_dir / ".git" / "info" / "exclude"
    if not exclude.parent.is_dir():
        return
    existing = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
    wanted = [f"{skills_dir_name}/skills/{name}/" for name in names]
    missing = [line for line in wanted if line not in existing.split()]
    if not missing:
        return
    prefix = "" if existing.endswith("\n") or not existing else "\n"
    exclude.write_text(existing + prefix + "\n".join(missing) + "\n", encoding="utf-8")
