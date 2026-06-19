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
               claude_bin: str = "claude",
               log_path: Path | None = None) -> str | None:
    """Hand the staging + commit off to the git-committer agent.

    The agent's output is captured (not streamed to the terminal) and, when
    ``log_path`` is given, written there -- mirroring how ``invoke_claude``
    logs every other agent call so the Reporter stays the only thing the
    terminal sees.
    """
    prompt = f'"@git-committer (agent)" commit the current changes ({message})'
    proc = subprocess.run(
        [claude_bin, "-p", prompt, "--permission-mode", "bypassPermissions"],
        cwd=str(project_dir),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(
            f"=== PROMPT ===\n{prompt}\n\n=== STDOUT ===\n{proc.stdout or ''}\n\n"
            f"=== STDERR ===\n{proc.stderr or ''}\n\n[exit code: {proc.returncode}]\n",
            encoding="utf-8",
        )
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(project_dir),
                         capture_output=True, text=True).stdout.strip()
    return sha or None
