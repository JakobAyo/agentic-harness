"""Spec model + spec loading."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from .frontmatter import parse_frontmatter

VALID_TYPES = {"feat", "fix", "chore", "debug"}

# A spec id is used verbatim as a path component (e.g. the per-spec log
# directory `<logs_root>/<id>/`), so it is restricted to a safe charset;
# `.` and `..` are rejected separately since they match the charset.
_SPEC_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def spec_id_error(spec_id: str) -> str | None:
    """Why `spec_id` is not a safe spec id, or None if it is."""
    if spec_id in (".", "..") or not _SPEC_ID_RE.match(spec_id):
        return (f"invalid spec id '{spec_id}': must match [A-Za-z0-9._-]+ "
                "and must not be '.' or '..'")
    return None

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
    review_panel: int | None = None  # per-spec reviewer count; None => use global default


# Matches a `## Heading` line, capturing the heading text (anything after
# the leading `## `, trailing whitespace trimmed).
_SECTION_HEADING_RE = re.compile(r"^\s*##\s+(.+?)\s*$")
# Strips a single trailing parenthetical, e.g. "(functional)" or
# "(technical — advisory)", so headings that only differ by that suffix
# normalize to the same section name.
_PAREN_SUFFIX_RE = re.compile(r"\s*\([^()]*\)\s*$")


def _normalize_section_name(heading_text: str) -> str:
    return _PAREN_SUFFIX_RE.sub("", heading_text).strip().lower()


def split_sections(body: str) -> dict[str, str]:
    """Split a spec body into its ``## `` sections, keyed by normalized name.

    A name is the heading text lowercased with any trailing parenthetical
    stripped, so ``## Goal (functional)`` and ``## GOAL`` both key as
    ``"goal"``. Each value is the section's own text (heading line plus
    body). A section whose body (everything after the heading line) is
    blank is dropped -- to callers, a heading with nothing under it is
    indistinguishable from a missing section.
    """
    lines = body.splitlines()
    headings = [(i, _normalize_section_name(m.group(1)))
                for i, line in enumerate(lines)
                if (m := _SECTION_HEADING_RE.match(line))]

    sections: dict[str, str] = {}
    for idx, (start, name) in enumerate(headings):
        end = headings[idx + 1][0] if idx + 1 < len(headings) else len(lines)
        content = "\n".join(lines[start + 1:end]).strip()
        if content:
            sections[name] = f"{lines[start].strip()}\n\n{content}"
    return sections


def select_sections(sections: dict[str, str], names: list[str],
                     required: set[str] | None = None) -> str | None:
    """Reassemble ``names`` (in order) from a :func:`split_sections` result.

    Returns ``None`` -- signalling "fall back to the full body" -- when any
    name listed in ``required`` is missing, or when nothing was selected at
    all. Names not in ``required`` are included only when present.
    """
    required = required or set()
    parts: list[str] = []
    for name in names:
        text = sections.get(name)
        if not text:
            if name in required:
                return None
            continue
        parts.append(text)
    return "\n\n".join(parts) if parts else None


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
        id_err = spec_id_error(tid)
        if id_err:
            raise ValueError(f"{id_err} (in {p})")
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
        if branch is not None:
            # Imported lazily: git -> agent -> specs would otherwise cycle.
            from .git import branch_name_error
            branch_err = branch_name_error(branch)
            if branch_err:
                raise ValueError(f"{branch_err} (in {p})")

        review_panel_raw = meta.get("review_panel")
        try:
            review_panel = max(1, int(str(review_panel_raw).strip()))
        except (TypeError, ValueError):
            review_panel = None

        specs.append(Spec(
            id=tid,
            title=str(meta.get("title") or tid),
            verify=verify,
            body=body,
            path=p,
            content_hash=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
            type=spec_type,
            branch=branch,
            review_panel=review_panel,
        ))
    return specs
