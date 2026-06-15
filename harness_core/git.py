"""Git helpers: detect a work tree and let the git-committer agent commit."""

from __future__ import annotations

import subprocess
from pathlib import Path


def is_git_repo(project_dir: Path) -> bool:
    r = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=str(project_dir), capture_output=True, text=True,
    )
    return r.returncode == 0 and r.stdout.strip() == "true"


def git_commit(project_dir: Path, message: str,
               claude_bin: str = "claude") -> str | None:
    """Hand the staging + commit off to the git-committer agent."""
    subprocess.run(
        [claude_bin, "-p", f"@git-committer commit the current changes ({message})",
         "--permission-mode", "bypassPermissions"],
        cwd=str(project_dir),
    )
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(project_dir),
                         capture_output=True, text=True).stdout.strip()
    return sha or None
