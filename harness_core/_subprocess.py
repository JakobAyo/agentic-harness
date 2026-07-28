"""Shared subprocess helpers."""

from __future__ import annotations

import shlex
import shutil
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


def session_recorder() -> str | None:
    """Absolute path to the session-recording tool (util-linux `script`) if
    it's installed on this machine, else None -- debug mode falls back to an
    uncaptured launch when it's absent."""
    return shutil.which("script")


def build_recorded_cmd(cmd: list[str], *, transcript_path: Path,
                       status_path: Path, recorder: str) -> list[str]:
    """Wrap `cmd` so running it under a terminal emulator's `-e` records the
    full session to `transcript_path` and the *wrapped command's own* exit
    status to `status_path`.

    This is how debug mode recovers the real agent exit code: the terminal
    emulator's own exit code carries no information (measured to be 0
    regardless of the child's status on several emulators), so the status has
    to be captured from inside the terminal instead.
    """
    inner = f"{shlex.join(cmd)}; echo $? > {shlex.quote(str(status_path))}"
    return [recorder, "-q", "-e", "-c", inner, str(transcript_path)]
