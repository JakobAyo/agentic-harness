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

It also keeps the harness's own state dir (`.harness/` by default: logs with
full prompts and gate output) out of the target repo via `exclude_state_dir`.
Both use the repo-local `.git/info/exclude`, never a committed `.gitignore`.
"""

from __future__ import annotations

import shutil
import subprocess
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
    if not (project_dir / ".git").is_dir():
        return
    exclude = project_dir / ".git" / "info" / "exclude"
    _append_exclude(exclude, [(f"{skills_dir_name}/skills/{name}/",) for name in names])


def _append_exclude(exclude: Path, wanted: list[tuple[str, ...]]) -> None:
    """Append each entry's first spelling to `exclude` unless any of its
    equivalent spellings is already a line there. Creates the file (and a
    missing `info/` dir) as needed; idempotent."""
    existing = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
    present = {line.strip() for line in existing.splitlines()}
    missing = [spellings[0] for spellings in wanted
               if not any(s in present for s in spellings)]
    if not missing:
        return
    exclude.parent.mkdir(parents=True, exist_ok=True)
    prefix = "" if existing.endswith("\n") or not existing else "\n"
    exclude.write_text(existing + prefix + "\n".join(missing) + "\n", encoding="utf-8")


def _git_exclude_location(project_dir: Path) -> tuple[Path, Path] | None:
    """`(work tree root, info/exclude path)` for the repo containing
    `project_dir`, asking git so linked worktrees and projects nested in a
    larger repo resolve correctly. None outside a git work tree."""
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--show-toplevel", "--git-path", "info/exclude"],
            cwd=str(project_dir), capture_output=True, text=True,
        )
    except OSError:
        return None
    lines = r.stdout.splitlines()
    if r.returncode != 0 or len(lines) < 2:
        return None
    toplevel = Path(lines[0]).resolve()
    exclude = Path(lines[1])
    if not exclude.is_absolute():
        exclude = project_dir / exclude
    return toplevel, exclude.resolve()


def _is_inside(path: Path, root: Path) -> bool:
    try:  # Path.is_relative_to is 3.9+
        path.relative_to(root)
    except ValueError:
        return False
    return True


def exclude_state_dir(project_dir: Path, state_dir: Path) -> str | None:
    """Locally git-ignore the harness state dir when it lives inside the
    project, so its logs (full prompts, gate output) are never committed.

    Writes an anchored pattern (`/.harness/`, or `/<relative path>/` for a
    custom `--state-dir` inside the project) to the repo's `info/exclude`.
    Idempotent: nothing is added if the path is already listed, with or
    without the leading/trailing slash. Returns the pattern ensured, or None
    when nothing applies (not a git repo, state dir outside the project or
    equal to it).
    """
    project_dir = Path(project_dir).resolve()
    state_dir = Path(state_dir).resolve()
    if state_dir == project_dir or not _is_inside(state_dir, project_dir):
        return None
    location = _git_exclude_location(project_dir)
    if location is None:
        return None
    toplevel, exclude = location
    if not _is_inside(state_dir, toplevel):
        return None
    rel = state_dir.relative_to(toplevel).as_posix()
    pattern = f"/{rel}/"
    _append_exclude(exclude, [(pattern, rel, f"{rel}/", f"/{rel}")])
    return pattern
