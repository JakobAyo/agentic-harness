# React Coding Harness

An idempotent, agentic coding harness that drives **Claude Code (Sonnet 4.6)** in
headless mode through a list of task specs. For each task it prompts the model to
implement the change, runs your verification gates (lint → typecheck → test →
build), feeds failures back to the model and retries, and commits the result when
the task passes.

The harness is a single stdlib-only Python file (`harness.py`) — no `pip install`.

```
harness-engineering/
├── harness.py                         # the harness
├── tasks/
│   ├── TEMPLATE.md                    # copy this to author new tasks
│   └── 001-example-dark-mode-toggle.md
└── README.md
```

## Requirements

- Python 3.8+
- [Claude Code CLI](https://docs.claude.com/en/docs/claude-code) installed and
  authenticated (`claude --version` must work).
- A React project with the npm scripts your gates reference (`lint`, `test`,
  `build`, etc.).

## Usage

```bash
# Dry run: parse specs, show what would run and what would be skipped. No model calls.
python3 harness.py --specs ./tasks --project-dir /path/to/react-app --dry-run

# List tasks and their current state.
python3 harness.py --specs ./tasks --project-dir /path/to/react-app --list

# Real run.
python3 harness.py --specs ./tasks --project-dir /path/to/react-app
```

`--specs` accepts a **directory** of task files (run in sorted filename order — use
numeric prefixes like `001-`, `002-`) or a **single** `.md` file (one task).

## Writing tasks

Each task is one Markdown file with YAML frontmatter. Copy `tasks/TEMPLATE.md`:

```markdown
---
id: T-001
title: Add a dark mode toggle to the navbar
depends_on: []
verify:                 # optional — omit to use the default gates
  - npm run lint
  - npm run test
  - npm run build
---

## Goal
...

## Acceptance Criteria
- [ ] ...
```

- **`id`** — stable identifier used for state tracking. Keep it unique and don't
  recycle it.
- **`verify`** — per-task gate override. Omit it to use the harness defaults.
  Every listed command must exit `0` for the task to pass.
- The Markdown body (Goal / Context / Acceptance Criteria / Out of Scope) is sent
  to the model verbatim as the task description.

## The feedback loop

For each task, up to `--max-attempts` (default **5**) times:

1. Prompt Sonnet 4.6 to implement the task.
2. Run the gates in order, stopping at the first failure.
3. If a gate fails, the failing command + its output are fed back into the next
   attempt's prompt.
4. If all gates pass → **commit** (one commit per task) and move on.
5. If still failing after the last attempt → **halt the run** so a human can look
   at the logs. Later tasks do not run.

## Default gates

Auto-detected from your lockfile (`pnpm` / `yarn` / `bun` / `npm`):

```
<pm> run lint
npx tsc --noEmit
<pm> run test
<pm> run build
```

Override globally with repeated `--verify` flags, or per task with the `verify:`
frontmatter key.

> **Tests must exit, not watch.** The harness sets `CI=1` for gate commands, which
> makes Vitest / Jest / CRA run once and exit. If your test script ignores `CI`,
> point the gate at a non-watch command (e.g. `vitest run`, `jest --ci`).

## Idempotency

A run is driven entirely by the specs — re-running with the same specs does no
duplicate work:

- State lives in `<project-dir>/.harness/state.json`, keyed by task `id`.
- A task is **skipped** if it already `passed` **and** its file content hash is
  unchanged.
- **Edit a task file** and only that task re-runs (its hash changed); unchanged,
  already-passed tasks stay skipped.
- A halted/failed task is **not** marked passed, so a later run resumes by
  retrying it (with a fresh set of attempts).

To force a full redo, delete `.harness/state.json` (or the whole `.harness/` dir).

## Logs

Everything a human needs to review a run is under `.harness/logs/<task-id>/<run>/`:

- `attempt-N.claude.log` — the prompt sent to the model and its raw output.
- `attempt-N.verify-M.log` — each gate command's full output and exit code.

A per-task `attempts_log` summary is also kept in `state.json`.

## Key flags

| Flag | Default | Purpose |
|------|---------|---------|
| `--specs` | (required) | Task file or directory. |
| `--project-dir` | `.` | Root of the React project the agent edits. |
| `--state-dir` | `<project-dir>/.harness` | Where state + logs are written. |
| `--model` | `claude-sonnet-4-6` | Model used for coding. |
| `--max-attempts` | `5` | Retries per task before halting. |
| `--permission-mode` | `acceptEdits` | Passed to `claude` (auto-accepts file edits). |
| `--package-manager` | `auto` | Force `npm`/`pnpm`/`yarn`/`bun`. |
| `--verify` | (auto) | Override default gates globally (repeatable). |
| `--no-git` | off | Disable per-task commits. |
| `--dry-run` / `--list` | — | Inspect the plan / state without running. |
