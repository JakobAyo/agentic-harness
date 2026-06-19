# Coding Harness

An idempotent, agentic coding harness that drives **Claude Code (Sonnet 4.6)** in
headless mode through a list of task specs. It is **stack-agnostic** — it works
with a project in any language by auto-detecting the stack (or letting you name
the gates). For each task it prompts the model to implement the change, runs your
verification gates (lint → test → build), then has an **independent review agent
(Opus 4.8)** check that every acceptance criterion is actually met. Any failure —
a gate or the review — is fed back to the coder and retried; the result is
committed only once both pass.

The harness is stdlib-only — no `pip install`. `harness.py` is a thin entry point;
the implementation lives in the `harness_core/` package, split one responsibility
per module.

```
harness-engineering/
├── harness.py                         # entry point (python3 harness.py ...)
├── harness_core/                      # implementation, one responsibility / file
│   ├── config.py                      #   defaults, .env loading, Settings
│   ├── frontmatter.py                 #   YAML-frontmatter parser
│   ├── tasks.py                       #   Task model + spec loading
│   ├── state.py                       #   resumable, idempotent run state
│   ├── environment.py                 #   stack-profile detection + default gates
│   ├── commands.py                    #   shell execution with logging
│   ├── claude.py                      #   prompt building + headless invocation
│   ├── review.py                      #   acceptance-criteria review agent
│   ├── git.py                         #   per-task commits
│   ├── reporter.py                    #   color-aware wrapper for run output
│   ├── runner.py                      #   the per-task feedback loop
│   └── cli.py                         #   argument parsing + wiring
├── tasks/
│   ├── TEMPLATE.md                    # copy this to author new tasks
├── .env.example                       # copy to .env to set defaults
└── README.md
```

## Requirements

- Python 3.8+
- [Claude Code CLI](https://docs.claude.com/en/docs/claude-code) installed and
  authenticated (`claude --version` must work).
- A project in any language whose verification gates (lint / test / build, or
  whatever you configure) are runnable from its root.

## Usage

```bash
# Dry run: parse specs, show what would run and what would be skipped. No model calls.
python3 harness.py --specs ./tasks --project-dir /path/to/project --dry-run

# List tasks and their current state.
python3 harness.py --specs ./tasks --project-dir /path/to/project --list

# Real run.
python3 harness.py --specs ./tasks --project-dir /path/to/project
```

`--specs` accepts a **directory** of task files (run in sorted filename order — use
numeric prefixes like `001-`, `002-`) or a **single** `.md` file (one task).

## Configuration (`.env`)

Defaults can be set in a `.env` file so you don't have to repeat flags. Copy the
template and edit it:

```bash
cp .env.example .env
```

`.env` is loaded from the current working directory first, then from the repo
root. Precedence, highest first:

**explicit CLI flag → real (exported) environment variable → `.env` → built-in default**

`.env` is gitignored; `.env.example` is committed. Common variables (see
`.env.example` for the full list):

| Variable | CLI flag | Default |
|----------|----------|---------|
| `HARNESS_PROJECT_DIR` | `--project-dir` | `.` |
| `HARNESS_SPECS` | `--specs` | (required) |
| `HARNESS_STATE_DIR` | `--state-dir` | `<project-dir>/.harness` |
| `HARNESS_MODEL` | `--model` | `claude-opus-4-8` (review agent) |
| `HARNESS_CODING_MODEL` | `--coding-model` | `claude-sonnet-4-6` |
| `HARNESS_REVIEW` | `--no-review` | `1` (on) |
| `HARNESS_MAX_ATTEMPTS` | `--max-attempts` | `5` |
| `HARNESS_STACK` | `--stack` | `auto` |
| `HARNESS_VERIFY` | `--verify` | (auto from stack) |
| `HARNESS_PACKAGE_MANAGER` | `--package-manager` | `auto` |

With `HARNESS_SPECS` and `HARNESS_PROJECT_DIR` set in `.env`, a run is just:

```bash
python3 harness.py
```

## Writing tasks

Each task is one Markdown file with YAML frontmatter. Copy `tasks/TEMPLATE.md`:

```markdown
---
id: T-001
title: Add a dark mode toggle to the navbar
verify:                 # optional — omit to use the auto-detected stack gates
  - npm run lint        #   (use whatever commands fit the project's stack)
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
3. If all gates pass, an **independent review agent (Opus 4.8)** reads the task's
   acceptance criteria and the coder's uncommitted changes and votes PASS/FAIL on
   whether every criterion is genuinely met.
4. If a gate fails *or* the review returns FAIL, the failing command output (or
   the reviewer's findings) is fed back into the next attempt's prompt.
5. If all gates pass **and** the review passes → **commit** (one commit per task)
   and move on.
6. If still failing after the last attempt → **halt the run** so a human can look
   at the logs. Later tasks do not run.

The review agent is read-only — it inspects and judges, it never edits. Disable
it with `--no-review` / `HARNESS_REVIEW=0` to fall back to gates-only passing.

## Verification gates

Gates are the commands that prove a task is done — every one must exit `0`. They
are resolved with this precedence (highest first):

1. **Per-task `verify:`** in a task's frontmatter.
2. **Global override** — `--verify` (repeatable) or `HARNESS_VERIFY`
   (`;;`-separated). Use this for any stack you want to set explicitly.
3. **Auto-detected stack profile** — picked from marker files in `--project-dir`:

   | Stack | Detected by | Default gates |
   |-------|-------------|---------------|
   | `node` | `package.json` | `<pm> run lint`, `<pm> run test`, `<pm> run build` |
   | `python` | `pyproject.toml` / `setup.py` | `ruff check .`, `pytest` |
   | `rust` | `Cargo.toml` | `cargo fmt --check`, `cargo clippy … -D warnings`, `cargo test`, `cargo build` |
   | `go` | `go.mod` | `gofmt -l .`, `go vet ./...`, `go test ./...`, `go build ./...` |
   | `dotnet` | `*.sln` / `*.csproj` | `dotnet build`, `dotnet test` |
   | `gradle` | `build.gradle[.kts]` | `./gradlew build`, `./gradlew test` |
   | `maven` | `pom.xml` | `mvn -B verify` |
   | `make` | `Makefile` | `make lint`, `make test` |

   The `node` package manager (`pnpm`/`yarn`/`bun`/`npm`) is detected from the
   lockfile; force it with `--package-manager`. Force a whole profile with
   `--stack` (skips detection).
4. **Generic fallback** — no markers matched. The harness runs **no** gates and
   warns you to set `HARNESS_VERIFY` or per-task `verify:`.

To support a stack not listed above, you don't touch any code — just set
`HARNESS_VERIFY` once in `.env` (or `verify:` per task).

> **Tests must exit, not watch.** The harness sets `CI=1` for gate commands, which
> makes JS test runners (Vitest / Jest / CRA) run once and exit. If your test
> script ignores `CI`, point the gate at a non-watch command (e.g. `vitest run`,
> `jest --ci`).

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
- `attempt-N.review.log` — the review agent's prompt, findings, and verdict.

A per-task `attempts_log` summary is also kept in `state.json`.

## Key flags

| Flag | Default | Purpose |
|------|---------|---------|
| `--specs` | (required) | Task file or directory. |
| `--project-dir` | `.` | Root of the project the agent edits (any stack). |
| `--state-dir` | `<project-dir>/.harness` | Where state + logs are written. |
| `--model` | `claude-opus-4-8` | Model for the acceptance-criteria review agent. |
| `--coding-model` | `claude-sonnet-4-6` | Model used for the coding task. |
| `--no-review` | (review on) | Disable the review agent; pass on gates alone. |
| `--max-attempts` | `5` | Retries per task before halting. |
| `--max-failure-chars` | `8000` | Chars of failing output fed back to the model on retry. |
| `--permission-mode` | `acceptEdits` | Passed to `claude` (auto-accepts file edits). |
| `--stack` | `auto` | Force a stack profile (`node`/`python`/`rust`/`go`/…) or auto-detect. |
| `--package-manager` | `auto` | `node` stack only: force `npm`/`pnpm`/`yarn`/`bun`. |
| `--verify` | (auto) | Override default gates globally (repeatable). |
| `--telegram` / `--no-telegram` | on when creds set | Mirror terminal output to Telegram. |
| `--dry-run` / `--list` | — | Inspect the plan / state without running. |

## Watch a run from your phone (Telegram)

For long unattended runs, the harness can mirror everything it prints to a
Telegram chat. It taps the single stream all output funnels through, so what you
see in the chat matches the terminal (colors stripped, wrapped in monospace).

1. Message [@BotFather](https://t.me/BotFather) → `/newbot`, copy the token.
2. Send your new bot any message, then open
   `https://api.telegram.org/bot<TOKEN>/getUpdates` and read
   `result[].message.chat.id`.
3. Set both in `.env`:

   ```
   HARNESS_TELEGRAM_TOKEN=123456:ABC-DEF...
   HARNESS_TELEGRAM_CHAT_ID=987654321
   ```

The mirror activates only when **both** values are present. Output is batched and
flushed when the buffer fills, after a few seconds of silence, or at run end, so
the "attempt started" line still arrives during a long agent call. Sending is
best-effort: a bad token or network blip prints one warning and the run carries
on. Disable per run with `--no-telegram` (or `HARNESS_TELEGRAM=0`).
