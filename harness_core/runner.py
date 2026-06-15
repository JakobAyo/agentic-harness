"""The per-task feedback loop and the overall run orchestration."""

from __future__ import annotations

from datetime import datetime, timezone

from .claude import build_prompt, invoke_claude
from .commands import run_command
from .config import Settings
from .environment import default_verify, detect_package_manager
from .git import git_commit, is_git_repo
from .state import State
from .tasks import Task


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def resolve_gates(settings: Settings) -> list[str]:
    """Base gates for the run (CLI/.env override beats auto-detection)."""
    if settings.verify_override:
        return settings.verify_override
    pm = settings.package_manager
    if pm == "auto":
        pm = detect_package_manager(settings.project_dir)
    return default_verify(pm)


def process_task(task: Task, verify_cmds: list[str], state: State,
                 settings: Settings) -> str:
    print(f"\n=== {task.id}: {task.title} ===")
    print(f"    gates: {', '.join(verify_cmds) if verify_cmds else '(none)'}")

    run_ts = _now()
    log_base = settings.logs_root / task.id / run_ts
    rec = state.record(task.id)
    rec.update(status="in_progress", content_hash=task.content_hash,
               title=task.title, updated_at=run_ts)
    rec.setdefault("attempts_log", [])

    prev_failure: str | None = None
    for attempt in range(1, settings.max_attempts + 1):
        print(f"  -> attempt {attempt}/{settings.max_attempts}: invoking {settings.coding_model} ...")
        claude_log = log_base / f"attempt-{attempt}.claude.log"
        ok_claude, _ = invoke_claude(
            build_prompt(task, verify_cmds, prev_failure, settings.max_failure_chars),
            settings.project_dir, settings.coding_model, settings.permission_mode,
            settings.claude_bin, claude_log,
        )
        if not ok_claude:
            print(f"     ! claude reported an error (see {claude_log})")

        verify_ok, failure_report, failed_cmd = True, None, None
        for idx, cmd in enumerate(verify_cmds):
            vlog = log_base / f"attempt-{attempt}.verify-{idx}.log"
            print(f"     verify: {cmd}")
            code, output = run_command(cmd, settings.project_dir, vlog)
            if code != 0:
                verify_ok, failed_cmd = False, cmd
                failure_report = f"$ {cmd}\n(exit {code})\n\n{output}"
                print(f"       FAILED (exit {code}) -> {vlog}")
                break
            print("       ok")

        rec["attempts_log"].append({
            "attempt": attempt, "time": run_ts, "ok": verify_ok,
            "failed_cmd": failed_cmd,
            "claude_log": str(claude_log),
        })

        if verify_ok:
            commit = None
            if settings.git and is_git_repo(settings.project_dir):
                commit = git_commit(
                    settings.project_dir,
                    f"{settings.commit_prefix} {task.id} {task.title}",
                    settings.claude_bin,
                )
                print(f"  committed: {commit or '(nothing to commit)'}")
            elif settings.git:
                print("  ! git commit skipped (project dir is not a git repo)")
            rec.update(status="passed", attempts=attempt, commit=commit,
                       updated_at=_now())
            state.save()
            print(f"  PASSED ({task.id}) after {attempt} attempt(s)")
            return "passed"

        prev_failure = failure_report
        rec.update(status="failed", attempts=attempt, updated_at=_now())
        state.save()

    print(f"  HALT: {task.id} still failing after {settings.max_attempts} attempts.")
    print(f"        Logs: {log_base}")
    return "failed"


def run_tasks(tasks: list[Task], state: State, settings: Settings) -> int:
    """Run every task in order; halt on the first failure. Returns an exit code."""
    base_gates = resolve_gates(settings)
    for task in tasks:
        if state.is_passed(task):
            print(f"\n=== {task.id}: {task.title} ===\n  SKIP (already passed, spec unchanged)")
            continue
        gates = task.verify if task.verify is not None else base_gates
        status = process_task(task, gates, state, settings)
        if status != "passed":
            state.save()
            print(f"\nRun halted at {task.id}. Fix and re-run to resume.")
            return 1

    state.save()
    print("\nAll tasks passed. ✅")
    return 0
