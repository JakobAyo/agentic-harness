"""Command-line interface: parse args, build Settings, wire everything up."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from .config import Settings, env_defaults, load_dotenv
from .runner import resolve_gates, run_tasks
from .state import State
from .tasks import Task, load_tasks


def build_parser(defaults: dict) -> argparse.ArgumentParser:
    """Build the arg parser. `defaults` come from .env / built-ins; explicit
    CLI flags override them."""
    ap = argparse.ArgumentParser(
        prog="harness",
        description="Agentic coding harness for React (default Opus 4.8; codes with Sonnet 4.6). "
                    "Defaults can be set in a .env file; CLI flags override them.")
    ap.add_argument("--specs", default=defaults["specs"],
                    help="Path to a task .md file or a directory of task .md files "
                         "(or set HARNESS_SPECS).")
    ap.add_argument("--project-dir", default=defaults["project_dir"],
                    help="Root of the React project the agent edits (HARNESS_PROJECT_DIR).")
    ap.add_argument("--state-dir", default=defaults["state_dir"],
                    help="Where to store state + logs (default: <project-dir>/.harness).")
    ap.add_argument("--model", default=defaults["model"],
                    help="Default model for the harness (HARNESS_MODEL).")
    ap.add_argument("--coding-model", default=defaults["coding_model"],
                    help="Model used for the coding task (HARNESS_CODING_MODEL).")
    ap.add_argument("--max-attempts", type=int, default=defaults["max_attempts"])
    ap.add_argument("--max-failure-chars", type=int, default=defaults["max_failure_chars"],
                    help="How much failing output to feed back to the model on retry "
                         "(HARNESS_MAX_FAILURE_CHARS).")
    ap.add_argument("--permission-mode", default=defaults["permission_mode"],
                    help="claude --permission-mode (HARNESS_PERMISSION_MODE).")
    ap.add_argument("--claude-bin", default=defaults["claude_bin"])
    ap.add_argument("--package-manager", default=defaults["package_manager"],
                    choices=["auto", "npm", "pnpm", "yarn", "bun"])
    ap.add_argument("--verify", action="append", default=None,
                    help="Override default gates globally (repeatable).")
    ap.add_argument("--commit-prefix", default=defaults["commit_prefix"])
    ap.add_argument("--no-git", dest="git", action="store_false", default=defaults["git"],
                    help="Disable per-task commits.")
    ap.add_argument("--list", action="store_true", help="List tasks + state and exit.")
    ap.add_argument("--dry-run", action="store_true",
                    help="Show what would run (no model calls) and exit.")
    return ap


def settings_from_args(args: argparse.Namespace) -> Settings:
    project_dir = Path(args.project_dir).resolve()
    state_dir = (Path(args.state_dir).resolve() if args.state_dir
                 else project_dir / ".harness")
    return Settings(
        specs=Path(args.specs).resolve(),
        project_dir=project_dir,
        state_dir=state_dir,
        logs_root=state_dir / "logs",
        model=args.model,
        coding_model=args.coding_model,
        max_attempts=args.max_attempts,
        permission_mode=args.permission_mode,
        claude_bin=args.claude_bin,
        package_manager=args.package_manager,
        verify_override=args.verify,
        commit_prefix=args.commit_prefix,
        git=args.git,
        max_failure_chars=args.max_failure_chars,
    )


def cmd_list(tasks: list[Task], state: State) -> None:
    print(f"{'STATUS':<10} {'ID':<12} TITLE")
    for t in tasks:
        print(f"{state.status_of(t):<10} {t.id:<12} {t.title}")


def cmd_dry_run(tasks: list[Task], state: State, settings: Settings) -> None:
    base_gates = resolve_gates(settings)
    for t in tasks:
        gates = t.verify if t.verify is not None else base_gates
        status = state.status_of(t)
        action = "SKIP (passed)" if state.is_passed(t) else "RUN"
        print(f"  [{action}] {t.id} ({status}) gates={gates}")


def main() -> int:
    load_dotenv()
    defaults = env_defaults()
    args = build_parser(defaults).parse_args()

    if not args.specs:
        print("error: no specs given. Pass --specs or set HARNESS_SPECS in .env.",
              file=sys.stderr)
        return 2

    settings = settings_from_args(args)

    try:
        tasks = load_tasks(settings.specs)
    except (FileNotFoundError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if not tasks:
        print(f"error: no tasks found under {settings.specs}", file=sys.stderr)
        return 2

    state = State.load(settings.state_path)

    if args.list:
        cmd_list(tasks, state)
        return 0

    print(f"harness: {len(tasks)} task(s) | project={settings.project_dir} | "
          f"coding-model={settings.coding_model}")
    print(f"state:   {settings.state_dir}")

    if args.dry_run:
        cmd_dry_run(tasks, state, settings)
        return 0

    # Preflight: the claude binary must be runnable.
    if subprocess.run([settings.claude_bin, "--version"],
                      capture_output=True, text=True).returncode != 0:
        print(f"error: '{settings.claude_bin}' not runnable. Install/authenticate "
              "Claude Code or pass --claude-bin.", file=sys.stderr)
        return 2

    return run_tasks(tasks, state, settings)
