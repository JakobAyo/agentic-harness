"""Shell command execution with output tee'd to a log file."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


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
