"""Git helpers: detect a work tree and let the git-committer agent commit."""

from __future__ import annotations

import subprocess
from pathlib import Path

from ._subprocess import run_capped
from .config import DEFAULT_AGENT_TIMEOUT

def is_git_repo(project_dir: Path) -> bool:
    r = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=str(project_dir), capture_output=True, text=True,
    )
    return r.returncode == 0 and r.stdout.strip() == "true"


def working_tree_clean(project_dir: Path) -> bool:
    r = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=str(project_dir), capture_output=True, text=True,
    )
    return r.returncode == 0 and not r.stdout.strip()


def git_commit(project_dir: Path, message: str, spec_id: str,
               claude_bin: str = "claude",
               log_path: Path | None = None,
               timeout: int = DEFAULT_AGENT_TIMEOUT) -> str | None:
    """Hand staging + commit to the git-committer agent.

    The agent's output is captured (not streamed) and, when ``log_path`` is
    given, written there -- mirroring ``invoke_claude`` so the Reporter stays
    the only thing the terminal sees. ``spec_id`` is the driving task's id,
    appended as a `Spec: <id>` trailer so the commit stays linked to its spec.
    """
    before = _head(project_dir)
    prompt = (
        f'"@git-committer (agent)" commit the current changes ({message}). '
        f"Append this trailer verbatim to the commit message, as its own "
        f"paragraph after a blank line: Spec: {spec_id}"
    )
    returncode, out, err, timed_out = run_capped(
        [claude_bin, "-p", prompt, "--permission-mode", "acceptEdits"],
        cwd=project_dir, timeout=timeout,
    )
    if timed_out:
        err += f"\n[HARNESS: commit agent killed after {timeout}s]"
    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(
            f"=== PROMPT ===\n{prompt}\n\n=== STDOUT ===\n{out}\n\n"
            f"=== STDERR ===\n{err}\n\n[exit code: {returncode}]\n",
            encoding="utf-8",
        )
    # Only report a SHA if HEAD actually advanced: the agent may make no commit
    # (nothing staged, or it errored), and the unchanged HEAD must not be
    # mistaken for this task's commit.
    after = _head(project_dir)
    return after if after and after != before else None


def _head(project_dir: Path) -> str:
    """Current HEAD SHA, or '' if there is none (e.g. an empty repo)."""
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(project_dir),
        capture_output=True, text=True,
    ).stdout.strip()


def current_branch(project_dir: Path) -> str | None:
    """Name of the currently checked out branch, or None if detached/not a repo."""
    r = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=str(project_dir), capture_output=True, text=True,
    )
    if r.returncode != 0:
        return None
    name = r.stdout.strip()
    return name if name and name != "HEAD" else None


def _branch_exists(project_dir: Path, branch: str) -> bool:
    r = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
        cwd=str(project_dir), capture_output=True, text=True,
    )
    return r.returncode == 0


def switch_branch(project_dir: Path, branch: str, base: str | None = None) -> bool:
    """Check out `branch`, creating it from `base` (or HEAD) if it doesn't exist.

    Idempotent: a `branch` that already exists locally is just checked out,
    so calling this twice in a row (e.g. resuming a halted run) doesn't fail
    on "branch already exists". Returns whether the checkout succeeded.
    """
    if _branch_exists(project_dir, branch):
        cmd = ["git", "checkout", branch]
    else:
        cmd = ["git", "checkout", "-b", branch] + ([base] if base else [])
    r = subprocess.run(cmd, cwd=str(project_dir), capture_output=True, text=True)
    return r.returncode == 0


def push_branch(project_dir: Path, branch: str, remote: str = "origin") -> bool:
    """Push `branch` to `remote`, reporting success/failure instead of raising."""
    r = subprocess.run(
        ["git", "push", "-u", remote, branch],
        cwd=str(project_dir), capture_output=True, text=True,
    )
    return r.returncode == 0
