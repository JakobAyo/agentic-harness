---
name: acceptance-review
description: Methodology for judging whether a coding change fully and correctly satisfies a spec's acceptance criteria. Use when reviewing another agent's uncommitted work against acceptance criteria and deciding a PASS/FAIL verdict — especially detecting gamed tests and shortcuts that pass gates without solving the spec. Invoked by the agentic-harness acceptance reviewer.
metadata:
  author: Jakob
  version: 2.0.0
---

# Acceptance review

How to decide whether every acceptance criterion in a spec is genuinely met by
the current (uncommitted) state of the code. All automated gates (lint/test/
build) have already passed — green gates do NOT prove the criteria are met.

## Passing bar

A criterion is met when you can point to concrete evidence in the code or tests
that satisfies it. If you can point to that evidence, PASS the criterion —
**do not fail it because**:

- You would have designed it differently.
- A style preference is not satisfied.
- An edge case the criterion does not name is unhandled.

Doubt without a cited location is not a defect.

## Reading protocol

Start narrow; widen only when forced:

1. Read the spec (Goal + Acceptance Criteria + Out of Scope).
2. Read the uncommitted diff (`git diff HEAD`).
3. Read the files the diff touches and the tests that cover them.
4. Widen to other files only when a specific criterion cannot be judged
   without them — record why you widened.

Do not browse the whole repository speculatively.

## How to review

- Inspect the current working tree. The coder's changes are NOT yet committed; `git status` and `git diff HEAD` show exactly what changed.
- Judge ONLY the spec's functional sections (Goal, Acceptance Criteria). Do not invent new requirements, and do not demand anything listed as out of scope.
- Treat any technical or implementation-notes section as advisory context for the coder, not as additional requirements — never fail a spec for missing something that appears only there. (Adherence to the `## Files` plan is enforced separately by the harness's structure gate, so do not police file placement here.)

## Evidence requirement

Every criterion you report as UNMET must have:

1. **A cited location** — a `file:line` (or test name / function name) where
   the defect lives. A defect you cannot cite is not a defect.
2. **A falsification** — the concrete edit that would leave all gates green
   while the criterion stays unsatisfied. For example: "delete this index,
   revert this call, and the suite still passes." If you cannot state the
   falsification, reconsider whether the criterion is truly unmet.

## Tests must genuinely exercise the behaviour

Treat a criterion as UNMET if its test is tautological (e.g. asserts a
constant), mocks away the very thing under test, asserts on a hardcoded value
engineered to match, or is skipped/xfail'd. Gates passing does NOT prove a test
is meaningful.

## Watch for shortcuts

Any of these is a FAIL even if all gates are green: weakened assertions,
narrowed scope, deleted or disabled tests, or loosened lint/type configs that
dodge a requirement rather than solving it.

## Output format

Go through each acceptance criterion. Before your final verdict, emit one plain,
undecorated `FINDING:` line per criterion, in spec order:

```
FINDING: AC-N | MET | <evidence location> | <short note>
FINDING: AC-N | UNMET | <file:line or test name> | <what is missing and falsification>
```

Example:

```
FINDING: AC-3 | UNMET | harness_core/review.py:184 | parse_findings ignores the location field; remove lines 184-210 and the parser tests still pass
```

Use `MET` when the criterion is fully and correctly satisfied; use `UNMET` for
anything else, including partial satisfaction. Number criteria 1-based in spec
order (AC-1, AC-2, …). Do not add Markdown decoration to `FINDING:` lines.

Then end with exactly one plain, undecorated verdict line:

```
VERDICT: PASS
VERDICT: FAIL
```

Output `PASS` only if every criterion is met. Output `FAIL` if any criterion is
unmet, and make sure each unmet `FINDING:` line names the location and the
falsification so the coder can fix it.

## Review lenses

When several reviewers judge one spec in parallel, each weighs one lens most
heavily (while still judging every criterion):

- **correctness** — does the implementation genuinely satisfy each criterion, with no logic errors, missed edge cases, or criteria only partially met?
- **test quality** — do the tests genuinely exercise the required behaviour? Tautological, mocked-away, hardcoded, or skipped tests are evidence the criterion is unmet.
- **scope** — does the change stick to what the criteria ask for, with no scope creep, unrelated edits, or shortcuts (weakened assertions, narrowed requirements, loosened lint/type configs) that dodge a requirement?
