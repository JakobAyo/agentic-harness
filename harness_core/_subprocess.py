"""Shared subprocess helpers."""

from __future__ import annotations

import subprocess
from pathlib import Path


def run_capped(cmd, *, cwd: Path, timeout: int, env: dict | None = None,
               shell: bool = False,
               combine_stderr: bool = False) -> tuple[int, str, str, bool]:
    stderr_dest = subprocess.STDOUT if combine_stderr else subprocess.PIPE
    try:
        proc = subprocess.run(
            cmd, cwd=str(cwd), env=env, shell=shell, timeout=timeout,
            stdout=subprocess.PIPE, stderr=stderr_dest, text=True,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or "", False
    except subprocess.TimeoutExpired as e:
        return 124, e.stdout or "", e.stderr or "", True


def run_attached(cmd, *, cwd: Path) -> int:
    """Run `cmd` with its stdio attached to the real terminal (no capture)
    and block for the exit code -- used by debug mode to wait on an
    interactive terminal session the developer is typing into."""
    return subprocess.run(cmd, cwd=str(cwd)).returncode
