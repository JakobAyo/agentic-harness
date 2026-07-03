#!/usr/bin/env python3
"""Collect the current branch's commits since it diverged from a base branch.

Stdlib-only, mechanical data collection -- no prose, no judgment. Prints JSON
to stdout, oldest commit first:

    {
      "base": "<ref actually used>",
      "merge_base": "<sha>",
      "commits": [{"sha": "<short sha>", "subject": "...", "spec": "T-001" | null}, ...]
    }

The `spec` field is pulled from a `Spec: <id>` trailer in the commit body
(the convention harness_core/git.py uses when it commits a passed task).
Commits without that trailer still appear, with spec set to null.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys

SPEC_RE = re.compile(r"^Spec:\s*(\S+)", re.MULTILINE)

# Tried in order when --base is not given.
CANDIDATE_BASES = ["origin/develop", "develop", "origin/main", "main"]

RECORD_SEP = "\x1e"
FIELD_SEP = "\x1f"


def run(*args: str) -> str:
    r = subprocess.run(["git", *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout.strip()


def ref_exists(ref: str) -> bool:
    r = subprocess.run(["git", "rev-parse", "--verify", "--quiet", ref],
                        capture_output=True, text=True)
    return r.returncode == 0


def resolve_base(explicit: str | None) -> str:
    if explicit:
        if not ref_exists(explicit):
            raise RuntimeError(f"base ref {explicit!r} does not exist")
        return explicit
    for candidate in CANDIDATE_BASES:
        if ref_exists(candidate):
            return candidate
    raise RuntimeError(
        "no base branch found among " + ", ".join(CANDIDATE_BASES) +
        "; pass --base explicitly"
    )


def collect(base: str) -> dict:
    merge_base = run("merge-base", base, "HEAD")
    log = run(
        "log", "--reverse", "--no-merges", f"{merge_base}..HEAD",
        f"--format=%H{FIELD_SEP}%s{FIELD_SEP}%b{RECORD_SEP}",
    )

    commits = []
    for entry in filter(None, log.split(RECORD_SEP)):
        entry = entry.strip("\n")
        if not entry:
            continue
        sha, subject, body = (entry.split(FIELD_SEP, 2) + ["", ""])[:3]
        match = SPEC_RE.search(body)
        commits.append({
            "sha": sha[:7],
            "subject": subject,
            "spec": match.group(1) if match else None,
        })

    return {"base": base, "merge_base": merge_base, "commits": commits}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base", default=None,
        help="Base branch/ref to diff against (default: auto-detect "
             "origin/develop, develop, origin/main, or main, in that order).",
    )
    args = parser.parse_args()

    try:
        base = resolve_base(args.base)
        result = collect(base)
    except RuntimeError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
