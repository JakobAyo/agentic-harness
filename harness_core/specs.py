"""Spec model + spec loading."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from .frontmatter import parse_frontmatter

VALID_TYPES = {"feat", "fix", "chore", "debug"}

# The single type -> review-weight mapping: `chore` is gate-only (skips the
# acceptance reviewer); everything else -- including an absent or unrecognised
# type -- keeps the conservative default of running it.
_NO_REVIEW_TYPES = {"chore"}


def review_required(spec_type: str | None) -> bool:
    """Whether the acceptance-review agent should run for this spec type."""
    return spec_type not in _NO_REVIEW_TYPES


@dataclass
class Spec:
    id: str
    title: str
    verify: list[str] | None  # None => use harness default gates
    body: str
    path: Path
    content_hash: str
    type: str | None = None  # feat | fix | chore | debug; None => unset/unrecognised
    branch: str | None = None  # feature branch name; None => unset


def _as_list(value) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value]


def load_specs(specs: Path) -> list[Spec]:
    """Load specs from a single .md file or a directory of .md files.

    In a directory, files are run in sorted filename order. Use numeric
    prefixes (001-..., 002-...) to control ordering. TEMPLATE.md and files
    starting with '_' or '.' are ignored.
    """
    if specs.is_dir():
        files = [
            p for p in sorted(specs.glob("*.md"))
            if p.name != "TEMPLATE.md" and not p.name.startswith(("_", "."))
        ]
    elif specs.is_file():
        files = [specs]
    else:
        raise FileNotFoundError(f"specs path not found: {specs}")

    specs: list[Spec] = []
    seen_ids: set[str] = set()
    for p in files:
        raw = p.read_text(encoding="utf-8")
        meta, body = parse_frontmatter(raw)
        tid = str(meta.get("id") or p.stem)
        if tid in seen_ids:
            raise ValueError(f"duplicate spec id '{tid}' (in {p})")
        seen_ids.add(tid)

        verify_raw = meta.get("verify")
        # Absent or empty-string => None (use defaults). An explicit list
        # (even empty) overrides the defaults.
        verify = None if verify_raw in (None, "") else _as_list(verify_raw)

        type_raw = meta.get("type")
        spec_type = str(type_raw).strip().lower() if type_raw else None
        if spec_type not in VALID_TYPES:
            spec_type = None

        branch_raw = meta.get("branch")
        branch = str(branch_raw).strip() if branch_raw else None
        branch = branch or None

        specs.append(Spec(
            id=tid,
            title=str(meta.get("title") or tid),
            verify=verify,
            body=body,
            path=p,
            content_hash=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
            type=spec_type,
            branch=branch,
        ))
    return specs
