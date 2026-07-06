---
name: acceptance-review
description: Methodology for judging whether a coding change fully and correctly satisfies a spec's acceptance criteria. Use when reviewing another agent's uncommitted work against acceptance criteria and deciding a PASS/FAIL verdict — especially detecting gamed tests and shortcuts that pass gates without solving the spec. Invoked by the agentic-harness acceptance reviewer.
metadata:
  author: Jakob
  version: 1.0.0
---

# Acceptance review

How to decide whether every acceptance criterion in a spec is genuinely met by
the current (uncommitted) state of the code. All automated gates (lint/test/
build) have already passed — green gates do NOT prove the criteria are met.

## How to review

- Inspect the current working tree. The coder's changes are NOT yet committed; `git status` and `git diff HEAD` show exactly what changed.
- Read whatever files you need to confirm each acceptance criterion against the actual code and tests.
- Judge ONLY the spec's functional sections (Goal, Acceptance Criteria). Do not invent new requirements, and do not demand anything listed as out of scope.
- Treat any technical or implementation-notes section as advisory context for the coder, not as additional requirements — never fail a spec for missing something that appears only there. (Adherence to the `## Files` plan is enforced separately by the harness's structure gate, so do not police file placement here.)
- Be strict but fair: treat a criterion as met only when you can point to concrete evidence in the code or tests.

## Tests must genuinely exercise the behaviour

Treat a criterion as UNMET if its test is tautological (e.g. asserts a
constant), mocks away the very thing under test, asserts on a hardcoded value
engineered to match, or is skipped/xfail'd. Gates passing does NOT prove a test
is meaningful.

## Watch for shortcuts

Any of these is a FAIL even if all gates are green: weakened assertions,
narrowed scope, deleted or disabled tests, or loosened lint/type configs that
dodge a requirement rather than solving it.

## Review lenses

When several reviewers judge one spec in parallel, each weighs one lens most
heavily (while still judging every criterion):

- **correctness** — does the implementation genuinely satisfy each criterion, with no logic errors, missed edge cases, or criteria only partially met?
- **test quality** — do the tests genuinely exercise the required behaviour? Tautological, mocked-away, hardcoded, or skipped tests are evidence the criterion is unmet.
- **scope** — does the change stick to what the criteria ask for, with no scope creep, unrelated edits, or shortcuts that dodge a requirement?
