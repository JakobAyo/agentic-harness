"""The per-task feedback loop and the overall run orchestration."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

from .claude import build_prompt, invoke_claude
from .commands import run_command
from .config import Settings
from .docs import update_changelog, update_readme_best_effort
from .environment import resolve_profile
from .git import current_branch, git_commit, is_git_repo, push_branch, switch_branch
from .pr import build_pr_text, commits_since, open_pull_request
from .reporter import Reporter
from .review import review_acceptance
from .state import State
from .tasks import Task, review_required


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def resolve_gates(settings: Settings) -> list[str]:
    """Base gates for the run (CLI/.env override beats auto-detection)."""
    if settings.verify_override:
        return settings.verify_override
    profile = resolve_profile(settings.project_dir, settings.stack)
    return profile.gates(settings.project_dir, settings.package_manager, settings.min_coverage)


def _run_gates(verify_cmds: list[str], project_dir: Path, log_base: Path, attempt: int,
              gate_timeout: int, reporter: Reporter) -> tuple[bool, str | None, list[str]]:
    """Run every gate (no early exit), aggregating all failures into one report.

    Returns (all_passed, failure_report, failed_cmds).
    """
    failed_cmds: list[str] = []
    sections: list[str] = []
    for idx, cmd in enumerate(verify_cmds):
        vlog = log_base / f"attempt-{attempt}.verify-{idx}.log"
        t0 = time.monotonic()
        code, output = run_command(cmd, project_dir, vlog, gate_timeout)
        reporter.verify_result(cmd, code == 0, code, time.monotonic() - t0, vlog)
        if code != 0:
            failed_cmds.append(cmd)
            sections.append(f"$ {cmd}\n(exit {code})\n\n{output}")

    if not sections:
        return True, None, []
    return False, "\n\n---\n\n".join(sections), failed_cmds


def process_task(task: Task, verify_cmds: list[str], state: State,
                 settings: Settings, reporter: Reporter,
                 stack_name: str | None = None) -> str:
    reporter.task_header(task, verify_cmds)

    run_ts = _now()
    log_base = settings.logs_root / task.id / run_ts
    rec = state.record(task.id)
    rec.update(status="in_progress", content_hash=task.content_hash,
               title=task.title, updated_at=run_ts)
    rec.setdefault("attempts_log", [])

    failure_history: list[dict] = []
    for attempt in range(1, settings.max_attempts + 1):
        reporter.attempt_start(attempt, settings.max_attempts, settings.coding_model)
        claude_log = log_base / f"attempt-{attempt}.claude.log"
        t0 = time.monotonic()
        ok_claude, _ = invoke_claude(
            build_prompt(task, failure_history,
                         settings.max_failure_chars, stack_name),
            settings.project_dir, settings.coding_model, settings.permission_mode,
            settings.claude_bin, claude_log, settings.agent_timeout,
            log_composition=True,
        )
        reporter.model_done(ok_claude, time.monotonic() - t0, claude_log)

        verify_ok, failure_report, failed_cmds = _run_gates(
            verify_cmds, settings.project_dir, log_base, attempt,
            settings.gate_timeout, reporter,
        )

        # Acceptance-criteria review: an independent agent only runs once the
        # command gates are green, and its FAIL flows back like a gate failure.
        # The global switch (settings.review_enabled) is the master; a task's
        # `type` can additionally skip it (see tasks.review_required).
        review_ok: bool | None = None
        if verify_ok and settings.review_enabled and review_required(task.type):
            rlog = log_base / f"attempt-{attempt}.review.log"
            reporter.review_start(settings.review_model)
            t0 = time.monotonic()
            review_ok, findings = review_acceptance(
                task, settings.project_dir, settings.review_model,
                settings.review_permission_mode, settings.claude_bin, rlog,
                settings.max_failure_chars, settings.agent_timeout,
                settings.review_panel,
            )
            reporter.review_result(review_ok, time.monotonic() - t0, rlog)
            if not review_ok:
                verify_ok = False
                failure_report = (
                    "An independent reviewer judged the acceptance criteria "
                    "NOT yet met. Its findings (address every unmet criterion):"
                    "\n\n" + (findings or "")
                )

        rec["attempts_log"].append({
            "attempt": attempt, "time": run_ts, "ok": verify_ok,
            "failed_cmds": failed_cmds, "review_ok": review_ok,
            "claude_log": str(claude_log),
        })

        if verify_ok:
            commit = None
            if is_git_repo(settings.project_dir):
                commit = git_commit(
                    settings.project_dir,
                    f"{task.id} {task.title}",
                    task.id,
                    settings.claude_bin,
                    log_base / f"attempt-{attempt}.commit.log",
                    settings.agent_timeout,
                )
                reporter.committed(commit)
            else:
                reporter.commit_skipped()
            rec.update(status="passed", attempts=attempt, commit=commit,
                       updated_at=_now())
            state.save()
            reporter.task_passed(task, attempt)
            return "passed"

        failure_history.append({"attempt": attempt, "report": failure_report})
        rec.update(status="failed", attempts=attempt, updated_at=_now())
        state.save()

    reporter.task_failed(task, settings.max_attempts, log_base)
    return "failed"


def _finish_feature_group(base_branch: str, branch: str, group_tasks: list[Task],
                          settings: Settings, reporter: Reporter) -> None:
    """Best-effort docs pass once every task in a feature group has passed,
    then push the branch and open a pull request against `base_branch`:
    always append a CHANGELOG entry, make one best-effort attempt to update
    README.md, commit whatever changed, push, and open a PR. Opening the PR
    is the last automated action for this feature -- the harness never
    merges, approves, or closes it, so a human always reviews it. If the push
    or PR tooling fails, this warns with the manual commands and returns
    rather than halting the run.
    """
    log_base = settings.logs_root / "_features" / branch.replace("/", "_") / _now()
    update_changelog(settings.project_dir, group_tasks)
    update_readme_best_effort(
        settings.project_dir, group_tasks, settings.coding_model,
        settings.permission_mode, settings.claude_bin,
        log_base / "readme.log", settings.agent_timeout,
    )
    commit = git_commit(
        settings.project_dir, f"update docs for {branch}", group_tasks[-1].id,
        settings.claude_bin, log_base / "docs-commit.log", settings.agent_timeout,
    )
    reporter.feature_docs_updated(branch, commit)

    if not push_branch(settings.project_dir, branch):
        reporter.warn(
            f"could not push {branch} to origin. Push it and open the PR "
            f"yourself:\n    git push -u origin {branch}\n"
            f"    gh pr create --base {base_branch} --head {branch}"
        )
        return

    commits = commits_since(settings.project_dir, base_branch, branch)
    title, body = build_pr_text(branch, group_tasks, commits)
    ok, result = open_pull_request(settings.project_dir, base_branch, branch, title, body)
    if ok:
        reporter.pr_opened(branch, result)
    else:
        reporter.warn(
            f"could not open a pull request for {branch} ({result}). Open it "
            f"yourself:\n    gh pr create --base {base_branch} --head {branch} "
            f"--title \"{title}\""
        )


def run_tasks(tasks: list[Task], state: State, settings: Settings,
              reporter: Reporter) -> int:
    """Run every task in order; halt on the first failure. Returns an exit code."""
    base_gates = resolve_gates(settings)
    stack_name = resolve_profile(settings.project_dir, settings.stack).name

    # Feature-branch grouping: consecutive tasks sharing a `branch` value run
    # on that branch, branched from the run's starting ("base") branch --
    # never from a previous feature's branch. A task with no `branch` never
    # triggers a checkout, so branch-less runs behave exactly as before.
    use_branching = is_git_repo(settings.project_dir)
    base_branch = current_branch(settings.project_dir) if use_branching else None
    use_branching = use_branching and base_branch is not None
    active_branch: str | None = None
    group_tasks: list[Task] = []

    for i, task in enumerate(tasks):
        if state.is_passed(task):
            reporter.task_skipped(task)
            continue

        if use_branching and task.branch is not None and task.branch != active_branch:
            switch_branch(settings.project_dir, base_branch)
            switch_branch(settings.project_dir, task.branch, base=base_branch)
            active_branch = task.branch
            group_tasks = []

        gates = task.verify if task.verify is not None else base_gates
        status = process_task(task, gates, state, settings, reporter, stack_name)
        if status != "passed":
            state.save()
            reporter.summary()
            reporter.run_halted(task.id)
            return 1

        if use_branching and task.branch is not None:
            group_tasks.append(task)
            next_task = tasks[i + 1] if i + 1 < len(tasks) else None
            if next_task is None or next_task.branch != task.branch:
                _finish_feature_group(base_branch, task.branch, group_tasks,
                                      settings, reporter)
                group_tasks = []

    state.save()
    reporter.summary()
    reporter.run_passed()
    return 0
