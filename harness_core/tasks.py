"""Task model + spec loading."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from .frontmatter import parse_frontmatter


@dataclass
class Task:
    id: str
    title: str
    depends_on: list[str]
    verify: list[str] | None  # None => use harness default gates
    body: str
    path: Path
    content_hash: str


def _as_list(value) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value]


def load_tasks(specs: Path) -> list[Task]:
    """Load tasks from a single .md file or a directory of .md files.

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

    tasks: list[Task] = []
    seen_ids: set[str] = set()
    for p in files:
        raw = p.read_text(encoding="utf-8")
        meta, body = parse_frontmatter(raw)
        tid = str(meta.get("id") or p.stem)
        if tid in seen_ids:
            raise ValueError(f"duplicate task id '{tid}' (in {p})")
        seen_ids.add(tid)

        verify_raw = meta.get("verify")
        # Absent or empty-string => None (use defaults). An explicit list
        # (even empty) overrides the defaults.
        verify = None if verify_raw in (None, "") else _as_list(verify_raw)

        tasks.append(Task(
            id=tid,
            title=str(meta.get("title") or tid),
            depends_on=_as_list(meta.get("depends_on")),
            verify=verify,
            body=body,
            path=p,
            content_hash=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        ))
    return tasks
