---
# Stable identifier used for state tracking and `depends_on`. Keep it unique.
id: T-000
# Short imperative title (used in the commit message).
title: Short imperative title for the task
# IDs of tasks that must pass before this one (documentation/ordering aid).
depends_on: []
# OPTIONAL: override the harness's default gates for this task.
# Omit this key entirely to use the auto-detected stack's defaults.
# Every command listed here must exit 0 for the task to be marked passed.
# Use whatever commands fit the project's stack, e.g.:
verify:
  - <lint command>
  - <test command>
  - <build command>
---

## Goal

One or two sentences: what to build and why. Be concrete about the observable
outcome, not the implementation.

## Context

Files, modules, or patterns the implementer should know about. Point at the
relevant parts of the codebase so the agent doesn't have to guess.
(Optional — delete if not needed.)

## Acceptance Criteria

Make these observable and verifiable. The agent is told these must all hold,
and the `verify` commands above are run to check the computational ones.

- [ ] Observable behaviour 1
- [ ] Observable behaviour 2
- [ ] A test covers the new behaviour
- [ ] All verification gates (lint, test, build) exit 0

## Out of Scope

Anything explicitly NOT part of this task — keeps the agent from wandering.
(Optional — delete if not needed.)
