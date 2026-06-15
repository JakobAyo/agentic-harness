---
# Stable identifier used for state tracking and `depends_on`. Keep it unique.
id: T-000
# Short imperative title (used in the commit message).
title: Short imperative title for the task
# IDs of tasks that must pass before this one (documentation/ordering aid).
depends_on: []
# OPTIONAL: override the harness's default gates for this task.
# Omit this key entirely to use the defaults (lint, typecheck, test, build).
# Every command listed here must exit 0 for the task to be marked passed.
verify:
  - npm run lint
  - npm run test
  - npm run build
---

## Goal

One or two sentences: what to build and why. Be concrete about the observable
outcome, not the implementation.

## Context

Files, components, hooks, or patterns the implementer should know about.
Point at the relevant parts of the codebase so the agent doesn't have to guess.
(Optional — delete if not needed.)

## Acceptance Criteria

Make these observable and verifiable. The agent is told these must all hold,
and the `verify` commands above are run to check the computational ones.

- [ ] Observable behaviour 1
- [ ] Observable behaviour 2
- [ ] A test covers the new behaviour
- [ ] `npm run test`, `npm run lint`, and `npm run build` all exit 0

## Out of Scope

Anything explicitly NOT part of this task — keeps the agent from wandering.
(Optional — delete if not needed.)
