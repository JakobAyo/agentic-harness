---
# Stable identifier used for state tracking and `depends_on`. Keep it unique.
id: T-000
# Short imperative title (used in the commit message).
title: Short imperative title for the task
# IDs of tasks that must pass before this one (documentation/ordering aid).
depends_on: []
# OPTIONAL: feat | fix | chore | debug. Only `chore` skips the acceptance
# reviewer (gates only); every other value, or omitting this key, runs it.
type: feat
# OPTIONAL: the feature branch this task's work belongs on, e.g.
# feature/search-box. Give two or more *consecutive* tasks the same value to
# group them into one feature the harness branches out, completes, and merges
# back as a unit. Omit this key for a task that doesn't need branch grouping.
branch: feature/search-box
# OPTIONAL: override the harness's default gates for this task.
# Omit this key entirely to use the auto-detected stack's defaults.
# Every command listed here must exit 0 for the task to be marked passed.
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
(a task only passes once they exit 0), and a separate review agent checks every
criterion below is met — so describe the task's behaviour here, not the gates.

- [ ] Observable behaviour 1
- [ ] Observable behaviour 2
- [ ] A test covers the new behaviour

## Out of Scope

Anything explicitly NOT part of this task — keeps the agent from wandering.
(Optional — delete if not needed.)

## Files (technical — advisory)

A partial project tree of the files this task is expected to touch, so the coder
edits the right existing file in place instead of creating a duplicate. Show
enough of the tree to place each file in context — surrounding (untagged)
entries are just there to show where things live; you do not need the whole
repo. Tag the entries that change, at the end of the line:

- `-- MODIFY` — edit this existing file in place
- `-- ADD` — create this new file
- `-- DELETE` / `-- RENAME` — only when genuinely required

Use paths exactly as they appear in the repo; do not invent paths you haven't
confirmed. Advisory only — like Implementation Notes, the reviewer does not
treat this section as extra acceptance criteria.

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
the task may be mis-scoped: make the minimal necessary change and note it rather
than silently restructuring.
(Optional — delete if not needed.)

## Implementation Notes (technical — advisory)

Files, modules, or patterns the implementer should know about. Point at the
relevant parts of the codebase so the agent doesn't have to guess. Advisory
only — the reviewer does not treat this section as extra acceptance criteria.
(Optional — delete if not needed.)
