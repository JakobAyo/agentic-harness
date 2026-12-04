"""Command-line interface: parse args, build Settings, wire everything up."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from . import __version__
from .config import Settings, env_defaults, find_dotenv, load_dotenv
from .driver import get_driver
from .environment import known_stacks, resolve_profile
from .git import is_git_repo, working_tree_clean
from .reporter import Reporter
from .runner import resolve_gates, run_specs
from .skills import exclude_state_dir, sync_agent_skills
from .state import State
from .specs import Spec, load_specs
from .telegram import TeeStream, TelegramNotifier
from . import telemetry


def build_parser(defaults: dict) -> argparse.ArgumentParser:
    """Build the arg parser. `defaults` come from .env / built-ins; explicit
    CLI flags override them."""
    ap = argparse.ArgumentParser(
        prog="harness",
        description="Stack-agnostic agentic coding harness (default Opus 4.8; codes with "
                    "Sonnet 4.6). Auto-detects the project's stack for default gates; "
                    "defaults can be set in a .env file and CLI flags override them.")
    ap.add_argument("--version", action="version",
                    version=f"%(prog)s {__version__}")
    ap.add_argument("--env-file", metavar="PATH",
                    help="Load HARNESS_* settings from this file only, instead of "
                         "searching for .env in the current directory and then the "
                         "harness repo root. Real environment variables still win.")
    ap.add_argument("--specs", default=defaults["specs"],
                    help="Path to a spec .md file or a directory of spec .md files "
                         "(or set HARNESS_SPECS).")
    ap.add_argument("--project-dir", default=defaults["project_dir"],
                    help="Root of the project the agent edits (HARNESS_PROJECT_DIR).")
    ap.add_argument("--state-dir", default=defaults["state_dir"],
                    help="Where to store state + logs (default: <project-dir>/.harness).")
    ap.add_argument("--model", default=defaults["model"],
                    help="Model for the acceptance-criteria review agent "
                         "(HARNESS_MODEL; default Opus 4.8).")
    ap.add_argument("--coding-model", default=defaults["coding_model"],
                    help="Model used for the coding itself (HARNESS_CODING_MODEL).")
    ap.add_argument("--no-review", dest="review", action="store_false",
                    default=defaults["review"],
                    help="Disable the acceptance-criteria review agent "
                         "(or set HARNESS_REVIEW=0). Specs then pass on gates alone.")
    ap.add_argument("--review-panel", type=int, default=defaults["review_panel"],
                    help="Number of independent reviewers to run per attempt; the "
                         "overall verdict is PASS only on a majority PASS "
                         "(HARNESS_REVIEW_PANEL; default 1, matching a single reviewer).")
    ap.add_argument("--no-structure-gate", dest="structure_gate", action="store_false",
                    default=defaults["structure_gate"],
                    help="Disable the file-structure gate that checks the coder "
                         "followed the spec's `## Files` plan (or set "
                         "HARNESS_STRUCTURE_GATE=0). Specs with no `## Files` "
                         "section are unaffected either way.")
    ap.add_argument("--no-baseline-gates", dest="baseline_gates", action="store_false",
                    default=defaults["baseline_gates"],
                    help="Disable the pre-attempt baseline gate run that measures, "
                         "once per spec on a clean tree, which gates are already "
                         "failing before the coder's first attempt (or set "
                         "HARNESS_BASELINE_GATES=0). A gate that failed at baseline "
                         "never fails an attempt; a dirty tree at spec start already "
                         "skips the baseline regardless of this flag.")
    ap.add_argument("--max-attempts", type=int, default=defaults["max_attempts"])
    ap.add_argument("--max-failure-chars", type=int, default=defaults["max_failure_chars"],
                    help="How much failing output to feed back to the model on retry "
                         "(HARNESS_MAX_FAILURE_CHARS).")
    ap.add_argument("--agent-timeout", type=int, default=defaults["agent_timeout"],
                    help="Hard cap (seconds) per claude agent call; a wedged agent is "
                         "killed (HARNESS_AGENT_TIMEOUT).")
    ap.add_argument("--gate-timeout", type=int, default=defaults["gate_timeout"],
                    help="Hard cap (seconds) per verification gate; a hung gate is "
                         "killed (HARNESS_GATE_TIMEOUT).")
    ap.add_argument("--debug", action="store_true", default=defaults["debug"],
                    help="Run the coder agent step in an interactive terminal seeded "
                         "with the same prompt, instead of headless (or set "
                         "HARNESS_DEBUG=1). The harness blocks until that terminal "
                         "session exits. Uses $TERMINAL, falling back to "
                         "x-terminal-emulator.")
    ap.add_argument("--debug-confirm", action="store_true",
                    default=defaults["debug_confirm"],
                    help="With --debug: when a reviewer step emits no usable verdict, "
                         "prompt on the harness's own terminal for pass/fail instead of "
                         "treating it as not-met (or set HARNESS_DEBUG_CONFIRM=1). "
                         "No-op outside debug mode or when the harness's stdin isn't a "
                         "TTY.")
    ap.add_argument("--allow-dirty", action="store_true",
                    help="Run even if the project's git tree has uncommitted changes "
                         "(otherwise the harness refuses, since the first spec's commit "
                         "would sweep them up).")
    ap.add_argument("--driver", default=defaults["driver"],
                    help="Backend that invokes the coding agent: claude | pi "
                         "(HARNESS_DRIVER; default: claude).")
    ap.add_argument("--permission-mode", default=defaults["permission_mode"],
                    help="claude --permission-mode for the coder (HARNESS_PERMISSION_MODE).")
    ap.add_argument("--review-permission-mode", default=defaults["review_permission_mode"],
                    help="claude --permission-mode for the read-only acceptance reviewer "
                         "(HARNESS_REVIEW_PERMISSION_MODE); must not allow edits.")
    ap.add_argument("--claude-bin", default=defaults["claude_bin"])
    ap.add_argument("--coder-tools", default=defaults["coder_tools"],
                    help="pi --tools allowlist for the coder (HARNESS_CODER_TOOLS). "
                         "Empty (default) keeps pi's built-in tools.")
    ap.add_argument("--review-tools", default=defaults["review_tools"],
                    help="pi --tools allowlist for the read-only acceptance reviewer "
                         "(HARNESS_REVIEW_TOOLS; default 'read,grep,find,ls'); must not "
                         "allow edits.")
    ap.add_argument("--pi-bin", default=defaults["pi_bin"],
                    help="pi binary (HARNESS_PI_BIN).")
    ap.add_argument("--stack", default=defaults["stack"],
                    help="Force a stack profile instead of auto-detecting (HARNESS_STACK). "
                         "One of: auto | " + " | ".join(known_stacks()) + ".")
    ap.add_argument("--package-manager", default=defaults["package_manager"],
                    choices=["auto", "npm", "pnpm", "yarn", "bun"],
                    help="JS package manager for the 'node' stack (ignored by other stacks).")
    ap.add_argument("--min-coverage", type=int, default=defaults["min_coverage"],
                    help="Minimum test coverage percentage; adds a coverage-enforcing "
                         "gate for the node/python profiles (HARNESS_MIN_COVERAGE). "
                         "0 (default) disables it.")
    ap.add_argument("--verify", action="append", default=None,
                    help="Override default gates globally (repeatable; or set "
                         "HARNESS_VERIFY, ';;'-separated).")
    ap.add_argument("--telegram", dest="telegram", action="store_true",
                    default=defaults["telegram"],
                    help="Mirror terminal output to a Telegram chat (default on when "
                         "HARNESS_TELEGRAM_TOKEN + HARNESS_TELEGRAM_CHAT_ID are set).")
    ap.add_argument("--no-telegram", dest="telegram", action="store_false",
                    help="Disable the Telegram mirror even if creds are configured.")
    ap.add_argument("--telegram-token", default=defaults["telegram_token"],
                    help="Telegram bot token (HARNESS_TELEGRAM_TOKEN).")
    ap.add_argument("--telegram-chat-id", default=defaults["telegram_chat_id"],
                    help="Telegram chat id to send to (HARNESS_TELEGRAM_CHAT_ID).")
    ap.add_argument("--telemetry-dir", default=defaults["telemetry_dir"],
                    help="Central directory for local diagnostic run data, shared "
                         "across projects (HARNESS_TELEMETRY_DIR; default: an "
                         "OS-appropriate per-machine data directory).")
    ap.add_argument("--no-telemetry", dest="telemetry", action="store_false",
                    default=defaults["telemetry"],
                    help="Disable local telemetry entirely: nothing is written to "
                         "the telemetry directory (or set HARNESS_TELEMETRY=0). "
                         "Telemetry is local-only and never uploaded.")
    ap.add_argument("--list", action="store_true", help="List specs + state and exit.")
    ap.add_argument("--dry-run", action="store_true",
                    help="Show what would run (no model calls) and exit.")
    # No CLI flag for the terminal emulator itself -- it's resolved from
    # $TERMINAL (config.env_defaults) -- but it still flows through the
    # Namespace like every other setting.
    ap.set_defaults(terminal=defaults["terminal"])
    return ap


def settings_from_args(args: argparse.Namespace) -> Settings:
    project_dir = Path(args.project_dir).resolve()
    state_dir = (Path(args.state_dir).resolve() if args.state_dir
                 else project_dir / ".harness")
    driver_cls = get_driver(args.driver)
    # Each driver expresses "who may edit" differently -- claude via a
    # permission mode, pi via a tool allowlist -- so the role config and the
    # resolved bin are picked per driver rather than threaded generically.
    if args.driver == "pi":
        driver = driver_cls(tools={
            "write": args.coder_tools,
            "read": args.review_tools,
        })
        bin = args.pi_bin
    else:
        driver = driver_cls(permission_modes={
            "write": args.permission_mode,
            "read": args.review_permission_mode,
        })
        bin = args.claude_bin
    return Settings(
        specs=Path(args.specs).resolve(),
        project_dir=project_dir,
        state_dir=state_dir,
        logs_root=state_dir / "logs",
        model=args.model,
        coding_model=args.coding_model,
        review_enabled=args.review,
        review_panel=args.review_panel,
        structure_gate_enabled=args.structure_gate,
        baseline_gates_enabled=args.baseline_gates,
        max_attempts=args.max_attempts,
        driver=driver,
        claude_bin=bin,
        package_manager=args.package_manager,
        stack=args.stack,
        min_coverage=args.min_coverage,
        verify_override=args.verify,
        max_failure_chars=args.max_failure_chars,
        agent_timeout=args.agent_timeout,
        gate_timeout=args.gate_timeout,
        debug=args.debug,
        terminal=args.terminal,
        debug_confirm=args.debug_confirm,
        telemetry_dir=telemetry.resolve_dir(args.telemetry_dir),
        telemetry_enabled=args.telemetry,
    )


def cmd_list(specs: list[Spec], state: State, reporter: Reporter) -> None:
    reporter.spec_list(specs, state)


def cmd_dry_run(specs: list[Spec], state: State, settings: Settings,
                reporter: Reporter) -> None:
    base_gates = resolve_gates(settings)
    rows = []
    for t in specs:
        gates = t.verify if t.verify is not None else base_gates
        status = state.status_of(t)
        action = "SKIP (passed)" if state.is_passed(t) else "RUN"
        rows.append((action, t.id, status, gates))
    reporter.dry_run(rows)


def _load_env_file(argv: list[str]) -> bool:
    """Resolve and load the .env file before the real parser is built (its
    defaults depend on the environment). Honours `--env-file` via a minimal
    pre-parse; announces the loaded file on stderr. Returns False if an
    explicit `--env-file` does not exist."""
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--env-file")
    known, _ = pre.parse_known_args(argv)
    explicit = Path(known.env_file).expanduser() if known.env_file else None
    env_file = find_dotenv(explicit)
    if env_file is None:
        return True
    if not env_file.is_file():
        print(f"error: --env-file {env_file} does not exist", file=sys.stderr)
        return False
    load_dotenv(env_file)
    print(f"harness: loaded settings from {env_file.resolve()}", file=sys.stderr)
    return True


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not _load_env_file(argv):
        return 2
    try:
        defaults = env_defaults()
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    args = build_parser(defaults).parse_args(argv)

    if not args.specs:
        print("error: no specs given. Pass --specs or set HARNESS_SPECS in .env.",
              file=sys.stderr)
        return 2

    # An explicit --verify wins; otherwise fall back to HARNESS_VERIFY (.env).
    if args.verify is None:
        args.verify = defaults["verify"]

    try:
        settings = settings_from_args(args)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    try:
        specs = load_specs(settings.specs)
    except (FileNotFoundError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if not specs:
        print(f"error: no specs found under {settings.specs}", file=sys.stderr)
        return 2

    state = State.load(settings.state_path)

    # Optional Telegram mirror: tee Reporter output to a chat for unattended
    # runs. Active only when enabled AND both creds are present; --list never
    # mirrors. Sending is best-effort and never blocks the run.
    notifier = None
    stream = None
    if (args.telegram and args.telegram_token and args.telegram_chat_id
            and not args.list):
        notifier = TelegramNotifier(args.telegram_token, args.telegram_chat_id)
        stream = TeeStream(sys.stdout, notifier)
    reporter = Reporter(stream=stream)

    try:
        if args.list:
            cmd_list(specs, state, reporter)
            return 0

        stack_name = resolve_profile(settings.project_dir, settings.stack).name
        gate_source = ("--verify/HARNESS_VERIFY" if settings.verify_override
                       else f"{stack_name} stack")
        reporter.run_header(len(specs), settings, gate_source)

        # Warn if specs relying on default gates would run with none configured.
        if not settings.verify_override and not resolve_gates(settings):
            reporter.warn(
                f"no default gates for this project (stack: {stack_name}). Specs "
                "without their own `verify:` will run with NO checks -- set "
                "HARNESS_VERIFY or add per-spec verify:.")

        if args.dry_run:
            cmd_dry_run(specs, state, settings, reporter)
            return 0

        # Keep the state dir (logs with full prompts + gate output) out of the
        # target repo before anything is written there. Done ahead of the
        # dirty-tree check so a previous run's untracked .harness/ doesn't
        # count as an uncommitted change.
        exclude_state_dir(settings.project_dir, settings.state_dir)

        if (not args.allow_dirty and is_git_repo(settings.project_dir)
                and not working_tree_clean(settings.project_dir)):
            print("error: project git tree has uncommitted changes; the first spec's "
                  "commit would sweep them up. Commit/stash them, or pass --allow-dirty.",
                  file=sys.stderr)
            return 2

        # Preflight: the active driver's binary must be runnable.
        bin_flag = "--pi-bin" if args.driver == "pi" else "--claude-bin"
        if subprocess.run([settings.claude_bin, "--version"],
                          capture_output=True, text=True).returncode != 0:
            print(f"error: '{settings.claude_bin}' not runnable. Install/authenticate "
                  f"the '{args.driver}' driver's CLI or pass {bin_flag}.", file=sys.stderr)
            return 2

        # Deliver bundled skills so the headless agents (cwd=project-dir) can
        # discover and lazy-load them instead of us inlining every methodology.
        synced = sync_agent_skills(settings.project_dir, settings.driver.skills_dir_name)
        if synced:
            reporter.skills_synced(synced)

        telemetry.begin_run(settings, specs, gates=resolve_gates(settings), stack=stack_name)

        with telemetry.run_guard():
            code = run_specs(specs, state, settings, reporter)
        telemetry.end_run(code)
        return code
    finally:
        if notifier:
            notifier.close()  # flush the tail of the run to Telegram
