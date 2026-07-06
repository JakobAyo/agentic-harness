#!/usr/bin/env python3
"""Replay-check the `## Files` sections of a spec backlog for consistency.

The harness runs specs in sorted-filename order, each applying its `## Files`
tree (tagged ``-- ADD`` / ``-- MODIFY`` / ``-- DELETE`` / ``-- RENAME`` plus
untagged *context* entries) on top of the project the previous specs produced.

This linter simulates that: it starts from an initial project tree and replays
every spec's Files ops in order, checking each op is legal against the tree the
earlier specs would have produced, then carries the resulting tree forward. So a
``-- MODIFY`` of a file nothing ever created, an ``-- ADD`` of a file that
already exists, a ``-- RENAME`` from a path a prior rename already moved, or a
context line pointing at a file that isn't there all surface as findings.

A path referenced but never created is a *phantom*. When a phantom's comment
also blames another spec as its origin (``(S-025)``, ``from S-019`` ...) and
that spec's own Files section never produces it, that is a hard error - the
attribution is provably wrong. A citation on a file that *does* exist in the
tree is treated as a harmless "see also" and ignored.

Baseline modes (where the initial tree comes from):

* **lenient** (default) - start empty; a reference to a path nothing created yet
  is a *warning* (assumed created by a section-less scaffold spec) unless its
  comment blames a specific spec that provably doesn't produce it (then: error).
  Runs anywhere with no setup; best for validating a fresh backlog.
* ``--project-dir PATH`` - seed the initial tree from the files on disk, so every
  unknown reference becomes a hard error (precise; use against a real/partway
  project where the scaffold already exists).
* ``--from-scratch`` - start empty and treat every unknown as an error (strict;
  also flags scaffold specs that omit their ``## Files`` ADDs).

Exit status is non-zero when any error is found (warnings alone exit 0).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, field

# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #

TAG_RE = re.compile(r"--\s+(ADD|MODIFY|DELETE|RENAME)\b(.*)$")
ID_RE = re.compile(r"^id:\s*(\S+)", re.MULTILINE)
CITE_RE = re.compile(r"\bS-\d+[A-Za-z]?\b")
RENAME_SRC_RE = re.compile(r"\bfrom\s+([^\s()]+)")
FILES_HEADER_RE = re.compile(r"^##\s+Files\b.*$", re.MULTILINE)
FENCE_RE = re.compile(r"```[a-zA-Z]*\n(.*?)```", re.DOTALL)
INDENT_RE = re.compile(r"^([│├└─ ]*)")  # leading tree-drawing / indentation

# Framework/config/tooling scaffolding a section-less early spec (or
# create-next-app etc.) creates. Only suppresses *warnings* for a missing
# baseline; never suppresses an error (a blamed-but-innocent citation still
# errors even on an allow-listed path).
BASELINE_ALLOW = [
    re.compile(p)
    for p in (
        r"^package(-lock)?\.json$",
        r"^pnpm-lock\.yaml$",
        r"^tsconfig(\.\w+)?\.json$",
        r"^next\.config\.[jt]s$",
        r"^tailwind\.config\.[jt]s$",
        r"^postcss\.config\.[jt]s$",
        r"^vitest\.config\.[jt]s$",
        r"^vercel\.json$",
        r"^components\.json$",
        r"^middleware\.ts$",
        r"^instrumentation\.ts$",
        r"^sentry\.\w+\.config\.[jt]s$",
        r"^\.env(\..+)?$",
        r"^\.github/",
        r"^app/layout\.tsx$",
        r"^app/globals\.css$",
        r"^components/ui/",  # shadcn primitives
        r"^prisma/schema\.prisma$",
        r"^prisma/migrations/",
        r"^docs/",  # project planning docs
    )
]


@dataclass
class Entry:
    path: str
    is_dir: bool
    tag: str | None  # ADD | MODIFY | DELETE | RENAME | None(context)
    comment: str
    rename_src: str | None
    cited: list[str]
    line: int  # absolute line in the spec file


@dataclass
class Spec:
    file: str
    sid: str | None
    has_files: bool
    entries: list[Entry] = field(default_factory=list)
    # every path this spec's Files section references (targets, rename sources,
    # context) - used by the citation check.
    pathset: set[str] = field(default_factory=set)


def norm(path: str) -> str:
    path = path.strip().rstrip("/")
    if path.startswith("./"):  # strip a leading "./" prefix only - keep dotfiles
        path = path[2:]
    return path


def extract_files_block(text: str):
    """Return (block_text, first_content_line) or (None, 0)."""
    m = FILES_HEADER_RE.search(text)
    if not m:
        return None, 0
    fm = FENCE_RE.search(text[m.end():])
    if not fm:
        return None, 0
    start_char = m.end() + fm.start(1)
    first_line = text.count("\n", 0, start_char) + 1
    return fm.group(1), first_line


def parse_tree(block: str, base_line: int) -> list[Entry]:
    """Parse an ASCII `tree`-style block into fully-qualified entries."""
    entries: list[Entry] = []
    stack: dict[int, str] = {}  # depth -> dir name
    for i, raw in enumerate(block.splitlines()):
        if not raw.strip():
            continue
        indent = INDENT_RE.match(raw).group(1)
        depth = len(indent) // 4
        after = raw[len(indent):]
        if not after.strip():
            continue
        token = after.split()[0]

        tag = None
        comment = ""
        tm = TAG_RE.search(raw)
        if tm:
            tag = tm.group(1)
            comment = tm.group(2).strip()
        else:
            cm = re.search(r"#\s*(.*)$", after)
            if cm:
                comment = cm.group(1).strip()

        is_dir = token.endswith("/")
        # A real entry looks like a file (has an extension), a directory, or
        # carries a tag. Prose/continuation lines (wrapped comments) are skipped.
        if not (is_dir or "." in token or tag is not None):
            continue

        name = token.rstrip("/")
        comps = [stack[d] for d in range(depth) if d in stack]
        full = "/".join(comps + [name])

        for d in list(stack):  # drop deeper stack levels
            if d > depth:
                del stack[d]
        if is_dir:
            stack[depth] = name

        rename_src = None
        if tag == "RENAME":
            sm = RENAME_SRC_RE.search(comment)
            if sm:
                rename_src = norm(sm.group(1))

        entries.append(
            Entry(
                path=norm(full),
                is_dir=is_dir,
                tag=tag,
                comment=comment,
                rename_src=rename_src,
                cited=CITE_RE.findall(comment),
                line=base_line + i,
            )
        )
    return entries


def load_specs(specs_dir: str) -> list[Spec]:
    files = sorted(
        n for n in os.listdir(specs_dir)
        if n.endswith(".md") and n != "TEMPLATE.md" and not n.startswith(("_", "."))
    )  # sorted filename order == harness execution order

    specs: list[Spec] = []
    for name in files:
        text = open(os.path.join(specs_dir, name), encoding="utf-8").read()
        idm = ID_RE.search(text)
        block, base_line = extract_files_block(text)
        spec = Spec(file=name, sid=idm.group(1) if idm else None, has_files=block is not None)
        if block is not None:
            spec.entries = parse_tree(block, base_line)
            for e in spec.entries:
                spec.pathset.add(e.path)
                if e.rename_src:
                    spec.pathset.add(e.rename_src)
        specs.append(spec)
    return specs


# --------------------------------------------------------------------------- #
# Replay
# --------------------------------------------------------------------------- #

@dataclass
class Finding:
    level: str  # "error" | "warn"
    spec: str
    line: int
    path: str
    msg: str


def is_baseline(path: str) -> bool:
    return any(p.search(path) for p in BASELINE_ALLOW)


def seed_from_disk(project_dir: str) -> dict[str, dict]:
    ignore = {".git", "node_modules", ".next", "dist", "build", ".turbo", "coverage"}
    tree: dict[str, dict] = {}
    for root, dirs, filenames in os.walk(project_dir):
        dirs[:] = [d for d in dirs if d not in ignore]
        for fn in filenames:
            rel = os.path.relpath(os.path.join(root, fn), project_dir)
            tree[rel.replace(os.sep, "/")] = {"origin": "seed", "by": "disk"}
    return tree


class Replayer:
    def __init__(self, specs, mode, project_dir):
        self.specs = specs
        self.mode = mode  # "lenient" | "strict" | "disk"
        self.findings: list[Finding] = []
        self.by_id = {s.sid: s for s in specs if s.sid}
        self.tree: dict[str, dict] = seed_from_disk(project_dir) if project_dir else {}

    def add(self, level, spec, line, path, msg):
        self.findings.append(Finding(level, spec, line, path, msg))

    # -- shared handling for a reference to a path not in the tree ---------- #
    def handle_missing(self, spec: Spec, e: Entry, missing: str, verb: str):
        """A referenced path isn't in the tree. Blame the cited spec if it
        provably doesn't produce it; otherwise warn (lenient) / error (strict)."""
        blamed, misattributed, forward = [], [], []
        for cid in e.cited:
            if cid == spec.sid:
                continue
            cited = self.by_id.get(cid)
            if cited is None:
                self.add("warn", spec.file, e.line, missing,
                         f"cites {cid}, which is not a known spec id")
                continue
            if not cited.has_files:
                continue  # can't verify - cited spec declares no Files tree
            if missing in cited.pathset or e.path in cited.pathset:
                (forward if cited.file > spec.file else misattributed).append(cid)
            else:
                blamed.append(cid)

        if blamed and not (forward or misattributed):
            self.add("error", spec.file, e.line, missing,
                     f"{verb} `{missing}`, which no spec creates - its comment "
                     f"names {', '.join(blamed)} as the origin, but that spec's "
                     f"Files section never produces it")
        elif forward:
            self.add("warn", spec.file, e.line, missing,
                     f"{verb} `{missing}`, produced by {', '.join(forward)} which "
                     f"runs later - dependency/ordering is inverted")
        elif is_baseline(missing):
            pass  # framework/scaffold file - assume present, no warning
        elif self.mode == "lenient":
            self.add("warn", spec.file, e.line, missing,
                     f"{verb} `{missing}`, which no spec creates - assumed "
                     f"pre-existing (confirm a scaffold spec makes it or it's on disk)")
        else:
            self.add("error", spec.file, e.line, missing,
                     f"{verb} `{missing}`, which no spec creates"
                     + (" and is absent on disk" if self.mode == "disk" else ""))
        self.tree[missing] = {"origin": "assumed", "by": spec.sid or spec.file}

    def run(self):
        for spec in self.specs:
            if not spec.has_files:
                continue
            for e in spec.entries:
                if e.is_dir:
                    self.apply_dir(spec, e)
                else:
                    self.apply_file(spec, e)

    def apply_file(self, spec: Spec, e: Entry):
        p = e.path
        if e.tag == "ADD":
            if p in self.tree:
                info = self.tree[p]
                if info["origin"] == "assumed":
                    self.add("warn", spec.file, e.line, p,
                             f"ADD of a path an earlier spec ({info['by']}) already "
                             f"treated as existing - ordering/attribution issue")
                else:
                    self.add("error", spec.file, e.line, p,
                             f"ADD of a path already created by {info['by']} "
                             f"(should this be -- MODIFY?)")
            self.tree[p] = {"origin": "add", "by": spec.sid or spec.file}

        elif e.tag == "MODIFY":
            if p not in self.tree:
                self.handle_missing(spec, e, p, "MODIFY of")

        elif e.tag == "DELETE":
            if p in self.tree:
                del self.tree[p]
            else:
                self.handle_missing(spec, e, p, "DELETE of")

        elif e.tag == "RENAME":
            src = e.rename_src
            if src is None:
                self.add("warn", spec.file, e.line, p,
                         "RENAME without a parseable `from <path>` source")
            elif src in self.tree:
                del self.tree[src]
            else:
                self.handle_missing(spec, e, src, "RENAME source is")
                self.tree.pop(src, None)
            if p in self.tree and p != src:
                self.add("warn", spec.file, e.line, p,
                         f"RENAME target already exists (created by {self.tree[p]['by']})")
            self.tree[p] = {"origin": "rename", "by": spec.sid or spec.file}

        else:  # context (untagged) - assert it exists
            if p not in self.tree:
                self.handle_missing(spec, e, p, "context entry references")

    def apply_dir(self, spec: Spec, e: Entry):
        # Directory-level ops are informal: ADD is implicit (child files carry the
        # real ADDs), MODIFY/context are advisory and not asserted. Only DELETE
        # has a concrete effect on the tree.
        if e.tag == "DELETE":
            pref = e.path + "/"
            victims = [p for p in self.tree if p == e.path or p.startswith(pref)]
            if not victims:
                self.add("warn", spec.file, e.line, e.path,
                         "DELETE of a directory no file populates")
            for v in victims:
                del self.tree[v]


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--specs", default="./specs", help="specs directory (default ./specs)")
    ap.add_argument("--project-dir", help="seed the initial tree from files on disk (precise mode)")
    ap.add_argument("--from-scratch", action="store_true",
                    help="start from an empty tree and error on every unknown reference")
    ap.add_argument("--json", action="store_true", help="emit findings as JSON")
    args = ap.parse_args(argv)

    if not os.path.isdir(args.specs):
        print(f"error: specs dir not found: {args.specs}", file=sys.stderr)
        return 2

    mode = "disk" if args.project_dir else "strict" if args.from_scratch else "lenient"

    specs = load_specs(args.specs)
    rep = Replayer(specs, mode, args.project_dir)
    rep.run()

    errors = [f for f in rep.findings if f.level == "error"]
    warns = [f for f in rep.findings if f.level == "warn"]

    if args.json:
        print(json.dumps({
            "mode": mode,
            "specs_checked": sum(1 for s in specs if s.has_files),
            "errors": [f.__dict__ for f in errors],
            "warnings": [f.__dict__ for f in warns],
        }, indent=2))
        return 1 if errors else 0

    for f in rep.findings:
        icon = "✗ ERROR" if f.level == "error" else "⚠ warn "
        print(f"{icon}  {f.spec}:{f.line}  {f.path}\n          {f.msg}")

    checked = sum(1 for s in specs if s.has_files)
    print(f"\n{'-' * 70}")
    print(f"mode={mode}   Files-section specs: {checked}   "
          f"(no Files section, skipped: {len(specs) - checked})")
    print(f"errors: {len(errors)}   warnings: {len(warns)}")
    if errors:
        print("\nErrors are structural contradictions - fix them before running the harness.")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
