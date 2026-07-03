"""Push a finished feature branch and open a pull request for human review.

Once a feature group's tasks pass and its README/CHANGELOG update is
committed (see `harness_core.docs`), `harness_core.runner` calls into this
module to push the branch to `origin` and open a PR against the run's base
branch via the `gh` CLI. Opening the PR is the last automated action for a
feature -- this module never merges, approves, or closes anything, so a human
always reviews before it lands.

PR text follows the same shape `.claude/skills/pr-description` produces (a
title line, `## Summary`, and a `## Tasks Completed` table) and reads the
`Spec: <id>` trailer the same way that skill's `collect_commits.py` script
does, so the two stay consistent.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from ._subprocess import run_capped
from .tasks import Task

_SPEC_RE = re.compile(r"^Spec:\s*(\S+)", re.MULTILINE)
_RECORD_SEP = "\x1e"
_FIELD_SEP = "\x1f"


def gh_available(gh_bin: str = "gh") -> bool:
    """Whether the `gh` CLI is installed and runnable."""
    try:
        return subprocess.run([gh_bin, "--version"],
                              capture_output=True, text=True).returncode == 0
    except FileNotFoundError:
        return False


def commits_since(project_dir: Path, base: str, branch: str) -> list[dict]:
    """Commits on `branch` since it diverged from `base`, oldest first.

    Each entry has `sha` (short), `subject`, and `spec` (the `Spec: <id>`
    trailer if present, else None) -- mirroring
    `.claude/skills/pr-description/scripts/collect_commits.py` so PR text
    generated here matches that skill's shape.
    """
    r = subprocess.run(
        ["git", "log", "--reverse", "--no-merges", f"{base}..{branch}",
         f"--format=%H{_FIELD_SEP}%s{_FIELD_SEP}%b{_RECORD_SEP}"],
        cwd=str(project_dir), capture_output=True, text=True,
    )
    if r.returncode != 0:
        return []
    commits = []
    for entry in filter(None, r.stdout.split(_RECORD_SEP)):
        entry = entry.strip("\n")
        if not entry:
            continue
        sha, subject, body = (entry.split(_FIELD_SEP, 2) + ["", ""])[:3]
        match = _SPEC_RE.search(body)
        commits.append({"sha": sha[:7], "subject": subject,
                        "spec": match.group(1) if match else None})
    return commits


def _strip_spec_prefix(subject: str, spec: str | None) -> str:
    if spec and subject.startswith(f"{spec} "):
        return subject[len(spec) + 1:]
    return subject


def build_pr_text(branch: str, tasks: list[Task], commits: list[dict]) -> tuple[str, str]:
    """PR title + body for `branch`, matching the pr-description skill's
    fixed template (title line, `## Summary`, `## Tasks Completed` table)."""
    titles = [t.title for t in tasks]
    if len(titles) == 1:
        title = titles[0]
        summary = f"Completes {titles[0]} on `{branch}`."
    else:
        title = "; ".join(titles)
        summary = f"Completes {len(titles)} tasks on `{branch}`: {', '.join(titles)}."

    rows = "\n".join(
        f"| {c['spec'] or '--'} | {_strip_spec_prefix(c['subject'], c['spec'])} | {c['sha']} |"
        for c in commits
    )
    table = "| Spec | Title | Commit |\n|------|-------|--------|\n" + rows
    body = f"## Summary\n\n{summary}\n\n## Tasks Completed\n\n{table}\n"
    return title, body


def open_pull_request(project_dir: Path, base: str, branch: str, title: str,
                      body: str, gh_bin: str = "gh") -> tuple[bool, str]:
    """Open a PR for `branch` against `base` via `gh pr create`.

    Only ever opens a PR -- never merges, approves, or closes one. Returns
    (ok, url-on-success or an error message on failure).
    """
    code, out, err, _ = run_capped(
        [gh_bin, "pr", "create", "--base", base, "--head", branch,
         "--title", title, "--body", body],
        cwd=project_dir, timeout=60,
    )
    if code == 0:
        return True, out.strip()
    return False, (err or out).strip()
