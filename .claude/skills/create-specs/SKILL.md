---
name: create-specs
description: Author specs for the coding harness (harness.py), for a project in any language/stack. Use when the user wants to create a spec, a spec list, or a backlog for the harness to run — turns a feature/bug/refactor request into one or more numbered specs/NNN-*.md files that strictly follow specs/TEMPLATE.md.
---

# Create harness specs

Turn a request into one or more spec files under `specs/`, each strictly
following `specs/TEMPLATE.md`. The harness (`harness.py`) reads these files in
sorted filename order and drives Claude Code through them one at a time.

## When to use

The user wants to create work for the harness: "make a spec for X", "create a
spec list to build Y", "add specs to refactor Z". Each spec should be **one
coherent change that ends in a single passing commit**. Split anything larger
into several ordered specs.

## Workflow

1. **Read the template first.** Open `specs/TEMPLATE.md` and treat its structure
   as canonical (frontmatter keys + the functional Goal / Acceptance Criteria /
   Out of Scope sections, plus the technical — advisory Files and Implementation
   Notes sections). The reviewer judges only the functional sections; the Files
   and Implementation Notes sections are context for the coder, not extra
   requirements.

2. **Understand the target project.** Specs describe changes to the *target
   project* the harness edits (the `--project-dir`), in whatever language/stack
   it uses, not to this harness repo. If the user's request is vague about
   files/modules, ask 1–2 sharp questions or note reasonable assumptions in the
   Implementation Notes section rather than inventing specifics. Don't fabricate
   file paths you haven't been told about — describe the behaviour and let
   Implementation Notes point at what you do know.

3. **Decompose.** Break the request into the smallest set of independently
   commit-able specs. One spec = one commit. If spec B needs spec A's output,
   list A in B's `depends_on`. Keep dependencies linear and honest.

4. **Number the files.** Scan `specs/` for existing `NNN-*.md` files (ignore
   `TEMPLATE.md` and anything starting with `_` or `.`). Continue the sequence:
   next prefix = highest existing number + 1, zero-padded to 3 digits. Filenames
   are `NNN-kebab-case-title.md`. **Sorted filename order is execution order** —
   number dependencies before dependents.

5. **Assign unique ids.** Use `S-NNN` matching the file prefix (e.g.
   `004-add-search.md` → `id: S-004`). Ids must be globally unique across all
   spec files and must never be recycled — the harness keys its state on them.

6. **Write each file** following the format rules below. Then validate.

7. **Validate** in two steps.

   a. **Dry run** (no model calls) — parses every file:
      ```bash
      python3 harness.py --specs ./specs --project-dir <project> --dry-run
      ```
      or `--list` to see each spec's state. Fix any parse errors (e.g. a
      "duplicate spec id" error means an id collides).

   b. **Check the `## Files` sections** — replays each spec's Files tree on top
      of the previous specs' and flags cross-spec inconsistencies (a `-- MODIFY`
      of a file nothing creates, an `-- ADD` of a file that already exists, a
      `-- RENAME` from a moved path, a context/`(S-NNN)` citation that names a
      spec which doesn't produce the file):
      ```bash
      python3 .claude/skills/create-specs/scripts/check_specs_files.py --specs ./specs
      ```
      **Fix every error** — each is a structural contradiction (the script exits
      non-zero while any remain). Review the **warnings**: in the default lenient
      mode a reference to a path nothing in the backlog creates is only a warning,
      since a section-less scaffold spec (or the framework) may provide it —
      confirm each such file really is produced earlier or exists in the target
      project, then either add the missing `-- ADD` or leave it. If the target
      project already exists on disk, pass `--project-dir <project>` to resolve
      those warnings precisely (unknown references become hard errors).

   Then tell the user the files you created and that they passed the dry run and
   the Files-section check.

## Frontmatter — strict format

The harness uses a **minimal YAML parser**, not full YAML. Only these forms are
supported, so do not exceed them:

- `key: scalar` — e.g. `id: S-004`, `title: Add a search box`
- inline list `key: [a, b]` — e.g. `depends_on: [S-002, S-003]`
- block list:
  ```yaml
  verify:
    - <lint command>
    - <test command>
  ```
- `#` comment lines and blank lines are ignored.

Do **not** use nested maps, multiline (`|`/`>`) scalars, anchors, or any other
YAML feature — the parser will silently mishandle them.

Keys:

| Key | Required | Notes |
|-----|----------|-------|
| `id` | yes | `S-NNN`, unique, never recycled. |
| `title` | yes | Short imperative phrase; used in the commit message. |
| `depends_on` | yes | List of ids that must pass first (use `[]` if none). |
| `verify` | no | **Omit entirely** to use the harness's auto-detected stack gates (lint/test/build for the detected stack). Only include it to override gates for this one spec, using commands that fit the project's stack. An explicit list — even `[]` — replaces the defaults. |
| `branch` | no | Names the feature branch this spec's work belongs on, e.g. `feature/search-box`. Giving two or more specs the same `branch` value groups them into one feature that the harness branches, completes, and merges back as a unit. Specs sharing a feature **must be numbered consecutively** — the harness groups by sorted filename order, not by the `branch` value alone. |

## Body — strict format

Mirror `TEMPLATE.md`. The whole body is sent to the model verbatim, so make it
concrete and self-contained.

- **## Goal (functional)** (required) — one or two sentences on *what* to
  build and *why*, framed as an observable outcome, not an implementation.
- **## Acceptance Criteria (functional)** (required) — a `- [ ]` checklist of
  observable, verifiable behaviours. At least one criterion should require a
  test covering the new behaviour. Do **not** add a "gates pass" item: the
  harness enforces the gates itself (they have their own retry loop and a spec
  only proceeds once they exit 0), and an independent review agent checks these
  criteria against the functional sections only — so they should describe the
  spec's *behaviour*, not restate the gates.
- **## Out of Scope** (optional — delete if unused) — explicitly excluded work,
  to keep the agent from wandering.
- **## Files (technical — advisory)** (optional — delete the heading if unused)
  — a partial project tree (a `tree`-style code block) of the files the spec is
  expected to touch, so the coder edits the right existing file in place instead
  of creating a duplicate. Tag changed entries inline at the end of the line with
  `-- MODIFY`, `-- ADD`, or `-- DELETE`/`-- RENAME`; leave surrounding entries
  untagged as context. Show only paths you can confirm exist (or genuinely new
  files); do not invent paths. Advisory only, exactly like Implementation Notes
  — the reviewer does not treat it as extra requirements, so it guides the coder
  without risking spurious review failures.
- **## Implementation Notes (technical — advisory)** (optional — delete the
  heading if unused) — files, modules, patterns, and existing test conventions
  the implementer should know. Advisory only: the reviewer does not judge this
  section or treat it as additional requirements.

## Quality bar

- Acceptance criteria are observable and checkable, not "code is clean".
- Each spec is independently commit-able and minimal.
- `depends_on` and file numbering agree (a dependency has a lower number).
- No invented file paths; assumptions live in Implementation Notes, phrased as assumptions.
- Every `-- MODIFY`/`-- DELETE`/`-- RENAME` target and every context entry is a
  file an *earlier* spec creates (via `-- ADD`/`-- RENAME`) or that the target
  project already has; `-- ADD` is only for genuinely new files. When a comment
  says a file comes "from S-NNN", spec S-NNN's own `## Files` section must
  actually produce it.
- The dry run parses every file with no errors and no duplicate ids, and
  `check_specs_files.py` reports zero errors.
