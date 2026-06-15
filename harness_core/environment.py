"""Environment detection: package manager + default verification gates."""

from __future__ import annotations

from pathlib import Path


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
