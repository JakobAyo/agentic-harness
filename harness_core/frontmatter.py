"""Minimal YAML-frontmatter parser (the subset used by task specs)."""

from __future__ import annotations

import re


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def _scalar(value: str):
    """Parse a scalar or an inline list like [a, b]."""
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [_unquote(part) for part in inner.split(",")]
    return _unquote(value)


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """Split a markdown doc into (frontmatter dict, body).

    Frontmatter is the block between a leading `---` and the next `---`.
    Supported: `key: scalar`, `key: [a, b]`, and block lists:
        key:
          - item
          - item
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text

    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        return {}, text

    fm_lines = lines[1:end]
    body = "\n".join(lines[end + 1:]).strip("\n")

    meta: dict = {}
    i, n = 0, len(fm_lines)
    while i < n:
        raw = fm_lines[i]
        if not raw.strip() or raw.lstrip().startswith("#"):
            i += 1
            continue
        m = re.match(r"^([\w][\w\-]*)\s*:\s*(.*)$", raw)
        if not m:
            i += 1
            continue
        key, val = m.group(1), m.group(2).strip()
        if val == "":
            # Possibly a block list on the following indented lines.
            items, j = [], i + 1
            while j < n and re.match(r"^\s*-\s+", fm_lines[j]):
                item = re.sub(r"^\s*-\s+", "", fm_lines[j]).strip()
                items.append(_unquote(item))
                j += 1
            if items:
                meta[key] = items
                i = j
            else:
                meta[key] = ""
                i += 1
        else:
            meta[key] = _scalar(val)
            i += 1
    return meta, body
