# Writing specs

Each spec is one Markdown file with YAML frontmatter. Copy
[`specs/TEMPLATE.md`](../specs/TEMPLATE.md):

```markdown
---
id: S-001
title: Add a slugify() helper to texttools
depends_on: []          # optional — documentation/ordering aid
type: feat              # optional — feat|fix|chore|debug; only chore skips the reviewer
verify:                 # optional — omit to use the auto-detected stack gates
  - python3 -m py_compile texttools.py
  - python3 -m unittest tests.test_slugify -v
---

## Goal (functional)
One or two sentences: what to build and why (the observable outcome).

## Acceptance Criteria (functional)
- [ ] Observable behaviour 1
- [ ] Observable behaviour 2
- [ ] A test covers the new behaviour

## Out of Scope
Anything explicitly NOT part of this spec. (Optional.)

## Implementation Notes (technical — advisory)
Files/patterns the implementer should know about. (Optional.)
```

## Frontmatter fields

- **`id`** — stable identifier used for state tracking. Keep it unique and don't
  recycle it. (Falls back to the filename stem if omitted.) It must match
  `^[A-Za-z0-9._-]+$` — letters, digits, `.`, `_` and `-` only — because it
  becomes a directory name under `.harness/logs/` and in telemetry.
- **`title`** — short imperative title; also used in the commit message.
- **`type`** — optional `feat` / `fix` / `chore` / `debug`. Only `chore` skips
  the acceptance reviewer (gates-only); every other value, an unrecognised one,
  or omitting the key runs it. `--no-review` / `HARNESS_REVIEW=0` still overrides
  this globally.
- **`verify`** — per-spec gate override. Omit it to use the harness defaults
  (see [Verification gates](configuration.md#verification-gates)). Every listed
  command must exit `0` for the spec to pass. These are run as shell commands —
  see [Security model](../README.md#security-model).
- **`review_panel`** — optional number of independent acceptance reviewers for
  this spec only (overrides `--review-panel` / `HARNESS_REVIEW_PANEL`). PASS
  needs a majority; prefer an odd number.
- **`branch`** — optional feature-branch name (e.g. `feature/search-box`).
  Give two or more *consecutive* specs the same value to group them into one
  feature branch. The name is validated with git's ref-name rules. See
  [Feature branches](architecture.md#feature-branches) for what that triggers.
- **`depends_on`** — optional; documentation/ordering aid only.

## Body

The Markdown body (Goal / Acceptance Criteria / Out of Scope / Implementation
Notes) is sent to the coder verbatim as the spec description. The acceptance
reviewer and the structure gate each see only the `##` sections they actually
judge — Goal / Acceptance Criteria / Out of Scope for the reviewer, Goal /
Files for the structure gate — instead of the full body; Implementation Notes
is advisory context for the coder, never sent to either reviewer. If a spec's
required section (Acceptance Criteria, or Files for the structure gate) isn't
found under a recognised heading, the full body is sent instead so a criterion
can't silently go unjudged.

An optional `## Files` section lists the planned changeset with
`ADD`/`MODIFY`/`DELETE`/`RENAME` tags and is enforced by the
[structure gate](architecture.md#structure-gate).

## Discovery and ordering

`--specs` accepts a **directory** of spec files (run in sorted filename order —
use numeric prefixes like `001-`, `002-`) or a **single** `.md` file (one spec).
Files named `TEMPLATE.md` and any starting with `_` or `.` are ignored.
Duplicate spec `id`s are an error.

The bundled [`create-specs`](../.claude/skills/create-specs/SKILL.md) Claude
Code skill turns a feature/bug/refactor request into specs that follow the
template.
