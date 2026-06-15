#!/usr/bin/env python3
"""
Agentic coding harness for React projects.

Drives Claude Code in headless mode over a list of task specs. The default
model is Opus 4.8; the coding task itself is run with Sonnet 4.6.
For each task it:
  1. Skips the task if it already passed and its spec content is unchanged
     (idempotent: the only thing that changes a run is the specs file).
  2. Prompts the coding model (`claude -p`) to implement the task.
  3. Runs the verification gates (lint / typecheck / test / build).
  4. On failure, feeds the failing command + output back to the model and
     retries, up to --max-attempts times.
  5. On success, commits the change (one commit per verified task).
  6. If a task still fails after the last attempt, it HALTS the run so a
     human can inspect the logs in .harness/logs/<task-id>/.

Stdlib only -- no pip install required.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

# --------------------------------------------------------------------------- #
# Defaults
# --------------------------------------------------------------------------- #

DEFAULT_MODEL = "claude-opus-4-8"
DEFAULT_CODING_MODEL = "claude-sonnet-4-6"
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_PERMISSION_MODE = "acceptEdits"
DEFAULT_CLAUDE_BIN = "claude"
DEFAULT_COMMIT_PREFIX = "harness:"
STATE_VERSION = 1
MAX_FAILURE_CHARS = 8000  # how much failing output to feed back to the model


# --------------------------------------------------------------------------- #
# Minimal YAML-frontmatter parser (supports the subset used by task specs)
# --------------------------------------------------------------------------- #

def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def _scalar(value: str):
    """Parse a scalar or an inline list like [a, b]."""
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [_unquote(part) for part in inner.split(",")]
    return _unquote(value)


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """Split a markdown doc into (frontmatter dict, body).

    Frontmatter is the block between a leading `---` and the next `---`.
    Supported: `key: scalar`, `key: [a, b]`, and block lists:
        key:
          - item
          - item
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text

    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        return {}, text

    fm_lines = lines[1:end]
    body = "\n".join(lines[end + 1:]).strip("\n")

    meta: dict = {}
    i, n = 0, len(fm_lines)
    while i < n:
        raw = fm_lines[i]
        if not raw.strip() or raw.lstrip().startswith("#"):
            i += 1
            continue
        m = re.match(r"^([\w][\w\-]*)\s*:\s*(.*)$", raw)
        if not m:
            i += 1
            continue
        key, val = m.group(1), m.group(2).strip()
        if val == "":
            # Possibly a block list on the following indented lines.
            items, j = [], i + 1
            while j < n and re.match(r"^\s*-\s+", fm_lines[j]):
                item = re.sub(r"^\s*-\s+", "", fm_lines[j]).strip()
                items.append(_unquote(item))
                j += 1
            if items:
                meta[key] = items
                i = j
            else:
                meta[key] = ""
                i += 1
        else:
            meta[key] = _scalar(val)
            i += 1
    return meta, body


# --------------------------------------------------------------------------- #
# Task model
# --------------------------------------------------------------------------- #

@dataclass
class Task:
    id: str
    title: str
    depends_on: list[str]
    verify: list[str] | None  # None => use harness default gates
    body: str
    path: Path
    content_hash: str


def _as_list(value) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value]


def load_tasks(specs: Path) -> list[Task]:
    """Load tasks from a single .md file or a directory of .md files.

    In a directory, files are run in sorted filename order. Use numeric
    prefixes (001-..., 002-...) to control ordering. TEMPLATE.md and files
    starting with '_' or '.' are ignored.
    """
    if specs.is_dir():
        files = [
            p for p in sorted(specs.glob("*.md"))
            if p.name != "TEMPLATE.md" and not p.name.startswith(("_", "."))
        ]
    elif specs.is_file():
        files = [specs]
    else:
        raise FileNotFoundError(f"specs path not found: {specs}")

    tasks: list[Task] = []
    seen_ids: set[str] = set()
    for p in files:
        raw = p.read_text(encoding="utf-8")
        meta, body = parse_frontmatter(raw)
        tid = str(meta.get("id") or p.stem)
        if tid in seen_ids:
            raise ValueError(f"duplicate task id '{tid}' (in {p})")
        seen_ids.add(tid)

        verify_raw = meta.get("verify")
        # Absent or empty-string => None (use defaults). An explicit list
        # (even empty) overrides the defaults.
        verify = None if verify_raw in (None, "") else _as_list(verify_raw)

        tasks.append(Task(
            id=tid,
            title=str(meta.get("title") or tid),
            depends_on=_as_list(meta.get("depends_on")),
            verify=verify,
            body=body,
            path=p,
            content_hash=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        ))
    return tasks


# --------------------------------------------------------------------------- #
# State (resumable, idempotent)
# --------------------------------------------------------------------------- #

class State:
    def __init__(self, path: Path, data: dict):
        self.path = path
        self.data = data

    @classmethod
    def load(cls, path: Path) -> "State":
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
        else:
            data = {"version": STATE_VERSION, "tasks": {}}
        data.setdefault("tasks", {})
        return cls(path, data)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")

    def record(self, task_id: str) -> dict:
        return self.data["tasks"].setdefault(task_id, {})

    def is_passed(self, task: Task) -> bool:
        rec = self.data["tasks"].get(task.id)
        return bool(
            rec
            and rec.get("status") == "passed"
            and rec.get("content_hash") == task.content_hash
        )

    def status_of(self, task: Task) -> str:
        rec = self.data["tasks"].get(task.id)
        if not rec:
            return "pending"
        if rec.get("content_hash") != task.content_hash:
            return "changed"  # spec edited since last run -> will re-run
        return rec.get("status", "pending")


# --------------------------------------------------------------------------- #
# Environment detection
# --------------------------------------------------------------------------- #

def detect_package_manager(project_dir: Path) -> str:
    lockfiles = {
        "pnpm-lock.yaml": "pnpm",
        "yarn.lock": "yarn",
        "bun.lockb": "bun",
        "package-lock.json": "npm",
    }
    for lockfile, pm in lockfiles.items():
        if (project_dir / lockfile).exists():
            return pm
    return "npm"


def default_verify(pm: str) -> list[str]:
    return [
        f"{pm} run lint",
        "npx tsc --noEmit",
        f"{pm} run test",
        f"{pm} run build",
    ]


# --------------------------------------------------------------------------- #
# Command execution
# --------------------------------------------------------------------------- #

def _verify_env() -> dict:
    env = dict(os.environ)
    # Make test runners (vitest/jest/CRA) run once and exit instead of watching.
    env["CI"] = "1"
    env["FORCE_COLOR"] = "0"
    return env


def run_command(cmd: str, cwd: Path, log_path: Path) -> tuple[int, str]:
    """Run a shell command, tee output to a log file, return (exit_code, output)."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        cmd, cwd=str(cwd), env=_verify_env(), shell=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    output = proc.stdout or ""
    log_path.write_text(
        f"$ {cmd}\n(cwd: {cwd})\n\n{output}\n\n[exit code: {proc.returncode}]\n",
        encoding="utf-8",
    )
    return proc.returncode, output


# --------------------------------------------------------------------------- #
# Claude Code (headless) invocation
# --------------------------------------------------------------------------- #

def build_prompt(task: Task, verify_cmds: list[str], prev_failure: str | None) -> str:
    gates = "\n".join(f"  $ {c}" for c in verify_cmds) or "  (none)"
    parts = [
        "You are an automated coding agent working inside an existing React "
        "project. You are implementing EXACTLY ONE task. Do not work ahead on "
        "other tasks.",
        "",
        f"## Task: {task.id} — {task.title}",
        "",
        task.body,
        "",
        "## How your work will be verified",
        "After you finish, the harness runs these commands from the project "
        "root. They MUST all exit 0:",
        gates,
        "",
        "Implement the task so that every acceptance criterion is met and all "
        "verification commands pass.",
        "",
        "## Rules",
        "- Follow the existing code style, structure, and conventions of the project.",
        "- Change only what is needed for THIS task; do not refactor unrelated code.",
        "- Fix the real cause of failures; do not weaken tests, types, or lint configs to pass.",
        "- Do NOT run git commands; the harness handles commits.",
    ]
    if prev_failure:
        parts += [
            "",
            "## Your previous attempt FAILED verification",
            "Below is the failing command and its output. Diagnose the root "
            "cause and fix it.",
            "",
            "```",
            prev_failure[-MAX_FAILURE_CHARS:],
            "```",
        ]
    return "\n".join(parts)


def invoke_claude(prompt: str, project_dir: Path, model: str,
                  permission_mode: str, claude_bin: str,
                  log_path: Path) -> tuple[bool, str]:
    """Run `claude -p` headless. Returns (ok, result_text)."""
    cmd = [
        claude_bin, "-p", prompt,
        "--model", model,
        "--permission-mode", permission_mode,
        "--output-format", "json",
    ]
    proc = subprocess.run(
        cmd, cwd=str(project_dir),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    raw, err = proc.stdout or "", proc.stderr or ""
    result_text, is_error = raw, proc.returncode != 0
    try:
        data = json.loads(raw)
        result_text = data.get("result", raw)
        is_error = bool(data.get("is_error", is_error))
    except (json.JSONDecodeError, AttributeError):
        pass

    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(
        f"=== PROMPT ===\n{prompt}\n\n=== STDOUT ===\n{raw}\n\n"
        f"=== STDERR ===\n{err}\n\n[exit code: {proc.returncode}]\n",
        encoding="utf-8",
    )
    return (not is_error), result_text


# --------------------------------------------------------------------------- #
# Git
# --------------------------------------------------------------------------- #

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


# --------------------------------------------------------------------------- #
# Runner
# --------------------------------------------------------------------------- #

def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def process_task(task: Task, verify_cmds: list[str], state: State,
                 logs_root: Path, cfg: argparse.Namespace) -> str:
    print(f"\n=== {task.id}: {task.title} ===")
    print(f"    gates: {', '.join(verify_cmds) if verify_cmds else '(none)'}")

    run_ts = _now()
    log_base = logs_root / task.id / run_ts
    rec = state.record(task.id)
    rec.update(status="in_progress", content_hash=task.content_hash,
               title=task.title, updated_at=run_ts)
    rec.setdefault("attempts_log", [])

    prev_failure: str | None = None
    for attempt in range(1, cfg.max_attempts + 1):
        print(f"  -> attempt {attempt}/{cfg.max_attempts}: invoking {cfg.coding_model} ...")
        claude_log = log_base / f"attempt-{attempt}.claude.log"
        ok_claude, _ = invoke_claude(
            build_prompt(task, verify_cmds, prev_failure),
            cfg.project_dir, cfg.coding_model, cfg.permission_mode,
            cfg.claude_bin, claude_log,
        )
        if not ok_claude:
            print(f"     ! claude reported an error (see {claude_log})")

        verify_ok, failure_report, failed_cmd = True, None, None
        for idx, cmd in enumerate(verify_cmds):
            vlog = log_base / f"attempt-{attempt}.verify-{idx}.log"
            print(f"     verify: {cmd}")
            code, output = run_command(cmd, cfg.project_dir, vlog)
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
            if cfg.git and is_git_repo(cfg.project_dir):
                commit = git_commit(cfg.project_dir,
                                    f"{cfg.commit_prefix} {task.id} {task.title}")
                print(f"  committed: {commit or '(nothing to commit)'}")
            elif cfg.git:
                print("  ! git commit skipped (project dir is not a git repo)")
            rec.update(status="passed", attempts=attempt, commit=commit,
                       updated_at=_now())
            state.save()
            print(f"  PASSED ({task.id}) after {attempt} attempt(s)")
            return "passed"

        prev_failure = failure_report
        rec.update(status="failed", attempts=attempt, updated_at=_now())
        state.save()

    print(f"  HALT: {task.id} still failing after {cfg.max_attempts} attempts.")
    print(f"        Logs: {log_base}")
    return "failed"


def cmd_list(tasks: list[Task], state: State) -> None:
    print(f"{'STATUS':<10} {'ID':<12} TITLE")
    for t in tasks:
        print(f"{state.status_of(t):<10} {t.id:<12} {t.title}")


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Agentic coding harness for React (default Opus 4.8; codes with Sonnet 4.6).")
    ap.add_argument("--specs", required=True,
                    help="Path to a task .md file or a directory of task .md files.")
    ap.add_argument("--project-dir", default=".",
                    help="Root of the React project the agent edits (default: .).")
    ap.add_argument("--state-dir", default=None,
                    help="Where to store state + logs (default: <project-dir>/.harness).")
    ap.add_argument("--model", default=DEFAULT_MODEL,
                    help="Default model for the harness (default: claude-opus-4-8).")
    ap.add_argument("--coding-model", default=DEFAULT_CODING_MODEL,
                    help="Model used for the coding task (default: claude-sonnet-4-6).")
    ap.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    ap.add_argument("--permission-mode", default=DEFAULT_PERMISSION_MODE,
                    help="claude --permission-mode (default: acceptEdits).")
    ap.add_argument("--claude-bin", default=DEFAULT_CLAUDE_BIN)
    ap.add_argument("--package-manager", default="auto",
                    choices=["auto", "npm", "pnpm", "yarn", "bun"])
    ap.add_argument("--verify", action="append", default=None,
                    help="Override default gates globally (repeatable).")
    ap.add_argument("--commit-prefix", default=DEFAULT_COMMIT_PREFIX)
    ap.add_argument("--no-git", dest="git", action="store_false", default=True,
                    help="Disable per-task commits.")
    ap.add_argument("--list", action="store_true", help="List tasks + state and exit.")
    ap.add_argument("--dry-run", action="store_true",
                    help="Show what would run (no model calls) and exit.")
    cfg = ap.parse_args()

    cfg.project_dir = Path(cfg.project_dir).resolve()
    specs = Path(cfg.specs).resolve()
    state_dir = Path(cfg.state_dir).resolve() if cfg.state_dir else cfg.project_dir / ".harness"
    logs_root = state_dir / "logs"

    try:
        tasks = load_tasks(specs)
    except (FileNotFoundError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if not tasks:
        print(f"error: no tasks found under {specs}", file=sys.stderr)
        return 2

    state = State.load(state_dir / "state.json")

    pm = detect_package_manager(cfg.project_dir) if cfg.package_manager == "auto" else cfg.package_manager
    base_gates = cfg.verify if cfg.verify else default_verify(pm)

    if cfg.list:
        cmd_list(tasks, state)
        return 0

    print(f"harness: {len(tasks)} task(s) | project={cfg.project_dir} | pm={pm} | coding-model={cfg.coding_model}")
    print(f"state:   {state_dir}")

    if cfg.dry_run:
        for t in tasks:
            gates = t.verify if t.verify is not None else base_gates
            status = state.status_of(t)
            action = "SKIP (passed)" if state.is_passed(t) else "RUN"
            print(f"  [{action}] {t.id} ({status}) gates={gates}")
        return 0

    # Preflight: the claude binary must be runnable.
    if subprocess.run([cfg.claude_bin, "--version"],
                      capture_output=True, text=True).returncode != 0:
        print(f"error: '{cfg.claude_bin}' not runnable. Install/authenticate Claude Code "
              "or pass --claude-bin.", file=sys.stderr)
        return 2

    for task in tasks:
        if state.is_passed(task):
            print(f"\n=== {task.id}: {task.title} ===\n  SKIP (already passed, spec unchanged)")
            continue
        gates = task.verify if task.verify is not None else base_gates
        status = process_task(task, gates, state, logs_root, cfg)
        if status != "passed":
            state.save()
            print(f"\nRun halted at {task.id}. Fix and re-run to resume.")
            return 1

    state.save()
    print("\nAll tasks passed. ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
