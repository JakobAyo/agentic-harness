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
