"""Shell command execution with output tee'd to a log file."""

from __future__ import annotations

import os
from pathlib import Path

from ._subprocess import run_capped
from .config import DEFAULT_GATE_TIMEOUT


def _verify_env() -> dict:
    env = dict(os.environ)
    # Make test runners (vitest/jest/CRA) run once and exit instead of watching.
    env["CI"] = "1"
    env["FORCE_COLOR"] = "0"
    return env


def run_command(cmd: str, cwd: Path, log_path: Path,
                timeout: int = DEFAULT_GATE_TIMEOUT) -> tuple[int, str]:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    returncode, output, _, timed_out = run_capped(
        cmd, cwd=cwd, timeout=timeout, env=_verify_env(), shell=True,
        combine_stderr=True,
    )
    if timed_out:
        output += f"\n[HARNESS: gate killed after {timeout}s]"
    log_path.write_text(
        f"$ {cmd}\n(cwd: {cwd})\n\n{output}\n\n[exit code: {returncode}]\n",
        encoding="utf-8",
    )
    return returncode, output
