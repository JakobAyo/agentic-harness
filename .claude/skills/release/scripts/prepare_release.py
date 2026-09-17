#!/usr/bin/env python3
"""Release helpers for the agentic-harness repo.

Mechanical parts of the `release` skill: read/bump the single-source-of-truth
version in harness_core/__init__.py, surface commits since the last tag, and
verify a tag name matches the code version. All judgment (version choice,
changelog wording) stays with the caller.

Usage:
  prepare_release.py --status             # current version, last tag, commits since
  prepare_release.py --bump X.Y.Z         # set __version__ in __init__.py
  prepare_release.py --bump-dev X.Y.Z.devN  # set the between-releases dev marker
  prepare_release.py --check vX.Y.Z       # assert tag == __version__ (exit 1 if not)

`--bump-dev` is the `dev-version` skill's entry point: between releases
`develop` carries a `X.Y.Z.devN` pre-release marker so telemetry from
unmerged work is distinguishable from the last released version. A release
overwrites it via `--bump X.Y.Z`, which only accepts plain semver.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
INIT = REPO / "harness_core" / "__init__.py"
VERSION_RE = re.compile(r'^__version__\s*=\s*"([^"]+)"', re.MULTILINE)
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
DEV_RE = re.compile(r"^(\d+\.\d+\.\d+)\.dev(\d+)$")


def read_version() -> str:
    m = VERSION_RE.search(INIT.read_text(encoding="utf-8"))
    if not m:
        sys.exit(f"error: no __version__ found in {INIT}")
    return m.group(1)


def _write_version(version: str) -> None:
    text = INIT.read_text(encoding="utf-8")
    new, n = VERSION_RE.subn(f'__version__ = "{version}"', text)
    if n != 1:
        sys.exit(f"error: expected exactly one __version__ line, patched {n}")
    INIT.write_text(new, encoding="utf-8")


def bump(version: str) -> None:
    if not SEMVER_RE.match(version):
        sys.exit(f"error: '{version}' is not X.Y.Z semver")
    _write_version(version)
    print(f"bumped __version__ -> {version}")


def bump_dev(version: str) -> None:
    """Set the between-releases pre-release marker (X.Y.Z.devN)."""
    m = DEV_RE.match(version)
    if not m:
        sys.exit(f"error: '{version}' is not X.Y.Z.devN")
    target = m.group(1)
    # Not `last_tag()`: release tags sit on `main`, so they are not ancestors of
    # `develop` and `git describe` there reports a much older tag. Ask for the
    # exact tag instead.
    if _git("tag", "--list", f"v{target}"):
        sys.exit(
            f"error: v{target} is already released; "
            "pick the next unreleased version for the dev marker"
        )
    current = read_version()
    if current == version:
        print(f"__version__ already {version} -- nothing to do")
        return
    _write_version(version)
    print(f"bumped __version__ {current} -> {version}")


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(REPO), *args],
        capture_output=True, text=True, check=False,
    ).stdout.strip()


def last_tag() -> str | None:
    tag = _git("describe", "--tags", "--abbrev=0")
    return tag or None


def status() -> None:
    version = read_version()
    tag = last_tag()
    print(f"current __version__ : {version}")
    print(f"latest tag          : {tag or '(none)'}")
    rng = f"{tag}..HEAD" if tag else "HEAD"
    print(f"\ncommits since {tag or 'start'}:")
    log = _git("log", "--oneline", "--no-decorate", rng)
    print(log or "  (none)")


def check(tag: str) -> None:
    version = read_version()
    expected = f"v{version}"
    if tag != expected:
        sys.exit(f"MISMATCH: tag '{tag}' != v__version__ '{expected}'")
    print(f"OK: tag {tag} matches __version__ {version}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--status", action="store_true", help="show version, last tag, commits since")
    g.add_argument("--bump", metavar="X.Y.Z", help="set __version__ to this value")
    g.add_argument("--bump-dev", metavar="X.Y.Z.devN",
                   help="set the between-releases pre-release marker")
    g.add_argument("--check", metavar="vX.Y.Z", help="verify a tag matches __version__")
    args = ap.parse_args()

    if args.status:
        status()
    elif args.bump:
        bump(args.bump)
    elif args.bump_dev:
        bump_dev(args.bump_dev)
    elif args.check:
        check(args.check)


if __name__ == "__main__":
    main()
