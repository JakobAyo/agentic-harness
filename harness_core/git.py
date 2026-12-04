"""Git helpers: detect a work tree and let the git-committer agent commit."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

from .agent import invoke_agent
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


def working_tree_diff(project_dir: Path) -> str:
    """Plain-text diff of the working tree against HEAD: tracked changes
    (`git diff --no-color HEAD`) followed by the full content of every
    untracked, non-ignored file rendered as a diff against `/dev/null`.
    Returns `""` when there is nothing to show. Never raises on a diff
    "failure" from `--no-index` (exit 1 just means "differs", not an error).
    """
    parts: list[str] = []
    tracked = subprocess.run(
        ["git", "diff", "--no-color", "HEAD"],
        cwd=str(project_dir), capture_output=True, text=True, errors="replace",
    )
    if tracked.stdout:
        parts.append(tracked.stdout)

    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        cwd=str(project_dir), capture_output=True, text=True, errors="replace",
    )
    for path in untracked.stdout.splitlines():
        path = path.strip()
        if not path:
            continue
        r = subprocess.run(
            ["git", "diff", "--no-index", "--no-color", "--", "/dev/null", path],
            cwd=str(project_dir), capture_output=True, text=True, errors="replace",
        )
        if r.stdout:
            parts.append(r.stdout)
    return "".join(parts)


def tree_fingerprint(project_dir: Path) -> dict[str, str]:
    """Map every path `changed_paths` reports (tracked-vs-HEAD or untracked)
    to a SHA-256 hex digest of its current bytes, or `"deleted"` if the path
    no longer exists on disk -- so a before/after coder step comparison is a
    plain dict comparison.
    """
    fingerprint: dict[str, str] = {}
    for path in changed_paths(project_dir):
        try:
            data = (project_dir / path).read_bytes()
        except OSError:
            fingerprint[path] = "deleted"
            continue
        fingerprint[path] = hashlib.sha256(data).hexdigest()
    return fingerprint


def git_commit(project_dir: Path, message: str, spec_id: str, model: str,
               bin: str, driver, log_path: Path,
               timeout: int = DEFAULT_AGENT_TIMEOUT,
               debug: bool = False,
               terminal: str | None = None,
               exclude_paths: list[str] | None = None) -> str | None:
    """Hand staging + commit to the git-committer agent, routed through the
    same driver as every other agent call so the invocation stays in one
    place. ``spec_id`` is the driving spec's id, appended as a `Spec: <id>`
    trailer so the commit stays linked to its spec.

    The harness's own state directory (``.harness/`` plus any extra
    project-relative ``exclude_paths``, e.g. a custom ``--state-dir``) must
    never be committed; the prompt tells the agent so explicitly.
    """
    before = _head(project_dir)
    excluded = _commit_exclusions(exclude_paths)
    excluded_list = ", ".join(f"`{p}`" for p in excluded)
    prompt = (
        f"Commit the current changes ({message}). "
        "You are running unattended: nobody is available to answer a question, "
        "confirm a choice, or pick between alternatives. Do not ask a question, "
        "request confirmation, or propose options -- make the commit. "
        "If the project mandates a message convention (for example a ticket or "
        "issue prefix), derive it yourself from the project's own agent-instruction "
        "files and recent `git log` subjects; do not ask for it. If a convention "
        "needs information you genuinely cannot obtain, still commit -- use the "
        "closest compliant message you can construct and explain the substitution "
        "in your final message, rather than leaving the work uncommitted.\n\n"
        f"Never stage or commit the harness state directory ({excluded_list}) "
        "or anything inside it: it holds the harness's own state and logs, not "
        "project work. If any of it is staged -- e.g. picked up by `git add -A` "
        "or `git add .` -- unstage it with `git restore --staged -- <path>` "
        "before committing.\n\n"
        f"Append this trailer verbatim to the commit message, as its own "
        f"paragraph after a blank line: Spec: {spec_id}"
    )
    invoke_agent(prompt, project_dir, model, access="write", bin=bin,
                driver=driver, log_path=log_path, timeout=timeout,
                debug=debug, terminal=terminal, stage="commit")
    # Only report a SHA if HEAD actually advanced: the agent may make no commit
    # (nothing staged, or it errored), and the unchanged HEAD must not be
    # mistaken for this spec's commit.
    after = _head(project_dir)
    return after if after and after != before else None


def _commit_exclusions(extra: list[str] | None) -> list[str]:
    """`.harness/` plus any extra paths, normalised to a trailing-slash
    directory form and de-duplicated in order."""
    out: list[str] = []
    for p in [".harness", *(extra or [])]:
        p = p.strip().replace("\\", "/").rstrip("/")
        if not p or p == ".":
            continue
        p = f"{p}/"
        if p not in out:
            out.append(p)
    return out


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


def branch_name_error(branch: str) -> str | None:
    """Why `branch` is not a safe branch name, or None if it is.

    A name is rejected when it is empty, starts with ``-`` (git would parse
    it as an option), or fails ``git check-ref-format --branch``. A name that
    git *expands* (e.g. ``@{-1}``) is rejected too: the harness only ever
    checks out the literal name written in the spec.
    """
    if not branch:
        return "branch name is empty"
    if branch.startswith("-"):
        return f"invalid branch name '{branch}': must not start with '-'"
    try:
        r = subprocess.run(
            ["git", "check-ref-format", "--branch", branch],
            capture_output=True, text=True,
        )
    except OSError as e:
        return f"cannot validate branch name '{branch}': {e}"
    if r.returncode != 0 or r.stdout.strip() != branch:
        return (f"invalid branch name '{branch}': rejected by "
                "`git check-ref-format --branch`")
    return None


def checkout_branch(project_dir: Path, branch: str,
                    base: str | None = None) -> str | None:
    """Check out `branch`, creating it from `base` (or HEAD) if it doesn't exist.

    Idempotent: a `branch` that already exists locally is just checked out,
    so calling this twice in a row (e.g. resuming a halted run) doesn't fail
    on "branch already exists". Returns None on success, otherwise a
    human-readable reason the checkout failed (invalid name or git's stderr).
    """
    for name in (branch, base):
        if name is None:
            continue
        err = branch_name_error(name)
        if err:
            return err
    if _branch_exists(project_dir, branch):
        # `--` after the name pins it as a revision, never a pathspec.
        cmd = ["git", "checkout", branch, "--"]
    else:
        # `refs/heads/<base>` (validated above) can't be mistaken for an
        # option or a path; `-b <name>` takes its value positionally.
        cmd = (["git", "checkout", "-b", branch]
               + ([f"refs/heads/{base}"] if base else []) + ["--"])
    r = subprocess.run(cmd, cwd=str(project_dir), capture_output=True, text=True)
    if r.returncode == 0:
        return None
    detail = (r.stderr or r.stdout).strip() or f"exit code {r.returncode}"
    return f"git checkout of '{branch}' failed: {detail}"


def switch_branch(project_dir: Path, branch: str, base: str | None = None) -> bool:
    """Boolean form of :func:`checkout_branch`: whether the checkout succeeded."""
    return checkout_branch(project_dir, branch, base) is None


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
