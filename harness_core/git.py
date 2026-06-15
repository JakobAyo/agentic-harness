"""Git helpers: detect a work tree and commit per task."""

from __future__ import annotations

import subprocess
from pathlib import Path


def is_git_repo(project_dir: Path) -> bool:
    r = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=str(project_dir), capture_output=True, text=True,
    )
    return r.returncode == 0 and r.stdout.strip() == "true"


def git_commit(project_dir: Path, message: str) -> str | None:
    subprocess.run(["git", "add", "-A"], cwd=str(project_dir),
                   capture_output=True, text=True)
    r = subprocess.run(["git", "commit", "-m", message],
                       cwd=str(project_dir), capture_output=True, text=True)
    if r.returncode != 0:
        return None  # nothing to commit, or commit failed
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(project_dir),
                         capture_output=True, text=True).stdout.strip()
    return sha or None
