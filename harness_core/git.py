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


def changed_paths(project_dir: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    # Tracked changes vs HEAD (staged + unstaged), rename-aware.
    diff = subprocess.run(
        ["git", "diff", "--name-status", "-M", "HEAD"],
        cwd=str(project_dir), capture_output=True, text=True,
    )
    if diff.returncode == 0:
        for line in diff.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            code = parts[0]
            if code.startswith("R") and len(parts) >= 3:
                old, new = parts[1], parts[2]
                result[old] = "D"
                result[new] = "R"
            else:
                result[parts[1]] = code[0]
    # Untracked files (created, not yet staged) are the coder's adds.
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        cwd=str(project_dir), capture_output=True, text=True,
    )
    if untracked.returncode == 0:
        for p in untracked.stdout.splitlines():
            p = p.strip()
            if p:
                result.setdefault(p, "A")
    return result


def git_commit(project_dir: Path, message: str, spec_id: str,
               claude_bin: str = "claude",
               log_path: Path | None = None,
               timeout: int = DEFAULT_AGENT_TIMEOUT) -> str | None:
    """Hand staging + commit to the git-committer agent.

    The agent's output is captured (not streamed) and, when ``log_path`` is
    given, written there -- mirroring ``invoke_claude`` so the Reporter stays
    the only thing the terminal sees. ``spec_id`` is the driving spec's id,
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
    # mistaken for this spec's commit.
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


def merge_branch(project_dir: Path, into_branch: str, feature_branch: str,
                 message: str | None = None, no_ff: bool = True) -> str | None:
    """Check out `into_branch` and merge `feature_branch` into it.

    With ``no_ff=True`` (the default) a merge commit is always recorded even
    when the merge could fast-forward, so the feature's branch topology stays
    visible in the history graph. An explicit ``message`` is always passed so
    the merge never blocks on an editor in a headless run.

    Returns the resulting HEAD SHA on success, or None if the checkout or the
    merge failed. On a merge failure (e.g. a conflict) the half-done merge is
    aborted so the working tree is left clean for whatever runs next.
    """
    if not switch_branch(project_dir, into_branch):
        return None
    cmd = ["git", "merge"]
    if no_ff:
        cmd.append("--no-ff")
    if message is not None:
        cmd += ["-m", message]
    cmd.append(feature_branch)
    r = subprocess.run(cmd, cwd=str(project_dir), capture_output=True, text=True)
    if r.returncode != 0:
        subprocess.run(["git", "merge", "--abort"], cwd=str(project_dir),
                       capture_output=True, text=True)
        return None
    return _head(project_dir) or None
