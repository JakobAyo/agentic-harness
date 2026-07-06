---
# Stable identifier used for state tracking and `depends_on`. Keep it unique.
id: S-000
# Short imperative title (used in the commit message).
title: Short imperative title for the spec
# IDs of specs that must pass before this one (documentation/ordering aid).
depends_on: []
# OPTIONAL: feat | fix | chore | debug. Only `chore` skips the acceptance
# reviewer (gates only); every other value, or omitting this key, runs it.
type: feat
# OPTIONAL: the feature branch this spec's work belongs on, e.g.
# feature/search-box. Give two or more *consecutive* specs the same value to
# group them into one feature the harness branches out, completes, and merges
# back as a unit. Omit this key for a spec that doesn't need branch grouping.
branch: feature/search-box
# OPTIONAL: override the harness's default gates for this spec.
# Omit this key entirely to use the auto-detected stack's defaults.
# Every command listed here must exit 0 for the spec to be marked passed.
# Use whatever commands fit the project's stack, e.g.:
verify:
  - <lint command>
  - <test command>
  - <build command>
---

## Goal (functional)

One or two sentences: what to build and why. Be concrete about the observable
outcome, not the implementation.

## Acceptance Criteria (functional)

Make these observable and verifiable. The harness runs the `verify` gates itself
(a spec only passes once they exit 0), and a separate review agent checks every
criterion below is met — so describe the spec's behaviour here, not the gates.

- [ ] Observable behaviour 1
- [ ] Observable behaviour 2
- [ ] A test covers the new behaviour

## Out of Scope

Anything explicitly NOT part of this spec — keeps the agent from wandering.
(Optional — delete if not needed.)

## Files (technical — enforced by the structure gate)

A partial project tree of the files this spec is expected to touch, so the coder
edits the right existing file in place instead of creating a duplicate. Show
enough of the tree to place each file in context — surrounding (untagged)
entries are just there to show where things live; you do not need the whole
repo. Tag the entries that change, at the end of the line:

- `-- MODIFY` — edit this existing file in place
- `-- ADD` — create this new file
- `-- DELETE` / `-- RENAME` — only when genuinely required

Use paths exactly as they appear in the repo; do not invent paths you haven't
confirmed — the tags are checked. After the gates pass, the harness's **structure
gate** compares this plan against what the coder actually changed (a
deterministic diff, escalated to a review agent when they disagree) and fails the
spec if a tagged file was ignored in favour of a duplicate, or the project was
silently restructured. It stays a *partial* map, though: touching a file it
doesn't list is fine when justified (see below), so this is not a line-by-line
allow-list.

```text
src/
├── lib/
│   ├── schedule.ts                 -- MODIFY   add the recurring-event branch
│   └── ics/
│       ├── builder.ts              -- ADD      new .ics builder
│       └── builder.test.ts         -- ADD      golden-file cases
└── app/
    └── api/
        └── generate/
            └── route.ts            -- MODIFY   call the new builder
```

If a clean implementation needs a file not shown here, treat that as a signal
the spec may be mis-scoped: make the minimal necessary change and note it rather
than silently restructuring.
(Optional — delete if not needed.)

## Implementation Notes (technical — advisory)

Files, modules, or patterns the implementer should know about. Point at the
relevant parts of the codebase so the agent doesn't have to guess. Advisory
only — the reviewer does not treat this section as extra acceptance criteria.
(Optional — delete if not needed.)
