# Coding Harness

> An idempotent, **agentic** coding harness that drives **Claude Code** in
> headless mode through a list of task specs — implement → verify → review →
> commit, one task at a time, in any language.

The harness reads a folder of Markdown task specs and, for each one, asks a
**coding agent (Sonnet 4.6)** to implement the change. It then runs your
verification gates (lint → test → build) and has an **independent review agent
(Opus 4.8)** confirm that *every* acceptance criterion is genuinely met. Any
failure — a gate or the review — is fed back to the coder and retried. The work
is committed only once both pass. It is **stack-agnostic**: the stack is
auto-detected (or you name the gates yourself), so a Node, Python, Rust, Go,
.NET, Java, or Make project all work with zero code changes.

The harness is **stdlib-only** — no `pip install`. `harness.py` is a thin entry
point; the implementation lives in the `harness_core/` package, one
responsibility per module.

![A live harness run](docs/screenshots/03-run.png)

---

## Table of Contents

- [Why this exists](#why-this-exists)
- [How it works](#how-it-works)
  - [Architecture](#architecture)
  - [The feedback loop](#the-feedback-loop)
  - [One attempt, step by step](#one-attempt-step-by-step)
- [Screenshots](#screenshots)
- [Requirements](#requirements)
- [Quick start](#quick-start)
- [Writing tasks](#writing-tasks)
- [Feature branches](#feature-branches)
- [Configuration](#configuration)
  - [`.env` and precedence](#env-and-precedence)
  - [Environment variables](#environment-variables)
  - [Command-line flags](#command-line-flags)
- [Verification gates](#verification-gates)
- [Idempotency and resuming](#idempotency-and-resuming)
- [Logs and state](#logs-and-state)
- [Telegram mirror](#telegram-mirror)
- [Project layout](#project-layout)
- [License](#license)

---

## Why this exists

Letting an agent loose on a whole backlog tends to fail in two ways: it either
declares victory without really finishing, or it quietly weakens a test to make
the build go green. This harness closes both gaps.

- **One task at a time.** Each spec is implemented and committed on its own, so
  history stays readable and a failure halts the run instead of snowballing.
  Every commit carries a `Spec: <id>` trailer linking it back to its driving task.
- **Two independent agents.** The coder writes; a separate reviewer on a
  *different model* judges the result against the acceptance criteria and is
  explicitly told to reject tautological tests, deleted tests, and loosened
  configs. Gates prove the code runs; the reviewer proves it's *right*.
- **Idempotent.** Re-running does no duplicate work — passed-and-unchanged tasks
  are skipped, edited tasks re-run, and a halted run resumes where it stopped.
- **Stack-agnostic & dependency-free.** Pure Python stdlib; the only
  stack-specific thing is "what commands prove a task is done", which is just a
  list of shell strings.

## How it works

### Architecture

```mermaid
flowchart LR
    subgraph inputs[Inputs]
        SPECS["tasks/*.md<br/>frontmatter + body"]
        ENVF[".env / env vars<br/>+ CLI flags"]
        PROJ["target project<br/>any stack"]
    end

    subgraph core["harness_core"]
        CLI["cli.py<br/>parse + wire"]
        CFG["config.py<br/>Settings"]
        TASKS["tasks.py<br/>frontmatter.py"]
        DETECT["environment.py<br/>stack to default gates"]
        RUNNER[["runner.py<br/>feedback loop"]]
        STATE[("state.py<br/>state.json")]
        REPORTER["reporter.py<br/>terminal output"]
    end

    subgraph agents["Claude Code (headless)"]
        CODER["coder<br/>Sonnet 4.6"]
        REVIEWER["reviewer<br/>Opus 4.8"]
        COMMITTER["git-committer"]
    end

    GATES{{"verification gates<br/>lint - test - build"}}

    ENVF --> CFG --> CLI
    SPECS --> TASKS --> CLI
    PROJ --> DETECT --> RUNNER
    CLI --> RUNNER
    RUNNER --> CODER
    RUNNER --> GATES
    RUNNER --> REVIEWER
    RUNNER --> COMMITTER
    RUNNER <--> STATE
    RUNNER --> REPORTER
    CODER -. edits .-> PROJ
    GATES -. run in .-> PROJ
    COMMITTER -. commits .-> PROJ
```

Each module owns one job: `cli.py` parses flags and wires everything together,
`config.py` resolves `Settings` from defaults / `.env` / flags, `tasks.py` +
`frontmatter.py` load the specs, `environment.py` detects the stack and its
default gates, and `runner.py` drives the per-task loop — calling out to the
coder (`claude.py`), the gates (`commands.py`), the reviewer (`review.py`), and
the committer (`git.py`), while `state.py` persists progress and `reporter.py`
renders everything you see in the terminal.

### The feedback loop

For each task, up to `--max-attempts` (default **5**) times:

```mermaid
flowchart TD
    START([next task]) --> SKIP{passed and<br/>spec unchanged?}
    SKIP -- yes --> SKIPPED[/skip/] --> NEXT([continue])
    SKIP -- no --> ATTEMPT["attempt n of max-attempts"]
    ATTEMPT --> CODE["coder implements the task<br/>Sonnet 4.6"]
    CODE --> GATES["run all gates<br/>collect every failure"]
    GATES -->|any gate fails| FB["aggregate failure output"]
    GATES -->|all pass| REVIEW{review enabled?}
    REVIEW -- no --> COMMIT
    REVIEW -- yes --> JUDGE["reviewer checks every<br/>acceptance criterion<br/>Opus 4.8"]
    JUDGE -->|FAIL| FB
    JUDGE -->|PASS| COMMIT[["commit one change<br/>git-committer"]]
    FB --> MORE{attempts left?}
    MORE -- yes --> ATTEMPT
    MORE -- no --> HALT([halt the run])
    COMMIT --> PASSED[/task passed/] --> NEXT
```

Feedback from *every* failed attempt is fed back into the next attempt's prompt
(older attempts condensed, the most recent in full), so the coder fixes the
*actual* problem without repeating a fix that already failed. If a
task is still failing after the last attempt, the run **halts** so a human can
look — later tasks do not run. The review agent is **read-only**: it inspects and
judges, it never edits. Disable it with `--no-review` / `HARNESS_REVIEW=0` to
fall back to gates-only passing, or skip it for a single task by marking that
spec `type: chore`.

### One attempt, step by step

```mermaid
sequenceDiagram
    participant R as runner
    participant C as coder (Sonnet 4.6)
    participant G as gates
    participant V as reviewer (Opus 4.8)
    participant Git as git-committer
    R->>C: prompt = task + gates + any prior failure
    C-->>R: edits files in the project
    R->>G: run lint / test / build
    alt any gate fails
        G-->>R: aggregated non-zero exits + output
        R->>C: retry with failure feedback
    else all gates pass
        G-->>R: all exit 0
        R->>V: review acceptance criteria (read-only)
        alt verdict FAIL
            V-->>R: findings
            R->>C: retry with reviewer feedback
        else verdict PASS
            V-->>R: PASS
            R->>Git: commit the changes
            Git-->>R: commit SHA
        end
    end
```

## Screenshots

**`--list`** — every task and its current state (`pending` / `passed` /
`failed` / `changed`), no model calls:

![harness --list](docs/screenshots/01-list.png)

**`--dry-run`** — the resolved run header (project, models, detected stack,
state dir) plus exactly what would run and with which gates. Still no model
calls:

![harness --dry-run](docs/screenshots/02-dry-run.png)

**A real run** — the per-task loop in action: the coder finishes, each gate is
checked, the acceptance review runs, the change is committed, and a summary table
closes the run:

![a live harness run](docs/screenshots/03-run.png)

## Requirements

- **Python 3.8+** (stdlib only — nothing to `pip install`).
- **[Claude Code CLI](https://docs.claude.com/en/docs/claude-code)** installed
  and authenticated — `claude --version` must work. The harness preflights this
  and exits early if it can't run.
- A project in **any language** whose verification gates (lint / test / build,
  or whatever you configure) are runnable from its root.
- **git** (optional but recommended) — when the project dir is a git repo, each
  passed task is committed; otherwise commits are skipped.

## Quick start

```bash
# 0. Clone the repo (it runs in place — no install step).
git clone https://github.com/JakobAyo/agentic-harness.git
cd agentic-harness

# 1. List tasks and their current state (no model calls).
python3 harness.py --specs ./tasks --project-dir /path/to/project --list

# 2. Dry run: parse specs, show what would run and with which gates (no model calls).
python3 harness.py --specs ./tasks --project-dir /path/to/project --dry-run

# 3. Real run.
python3 harness.py --specs ./tasks --project-dir /path/to/project
```

`--specs` accepts a **directory** of task files (run in sorted filename order —
use numeric prefixes like `001-`, `002-`) or a **single** `.md` file (one task).

Set `HARNESS_SPECS` and `HARNESS_PROJECT_DIR` in a `.env` (see
[Configuration](#configuration)) and a run is just:

```bash
python3 harness.py
```

> **Clean tree required.** If the target project is a git repo with uncommitted
> changes, the harness refuses to start (the first task's commit would sweep them
> up). Commit/stash them, or pass `--allow-dirty`.

## Writing tasks

Each task is one Markdown file with YAML frontmatter. Copy
[`tasks/TEMPLATE.md`](tasks/TEMPLATE.md):

```markdown
---
id: T-001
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
Anything explicitly NOT part of this task. (Optional.)

## Implementation Notes (technical — advisory)
Files/patterns the implementer should know about. (Optional.)
```

- **`id`** — stable identifier used for state tracking. Keep it unique and don't
  recycle it. (Falls back to the filename stem if omitted.)
- **`title`** — short imperative title; also used in the commit message.
- **`type`** — optional `feat` / `fix` / `chore` / `debug`. Only `chore` skips
  the acceptance reviewer (gates-only); every other value, an unrecognised one,
  or omitting the key runs it. `--no-review` / `HARNESS_REVIEW=0` still overrides
  this globally.
- **`verify`** — per-task gate override. Omit it to use the harness defaults.
  Every listed command must exit `0` for the task to pass.
- **`branch`** — optional feature-branch name (e.g. `feature/search-box`).
  Give two or more *consecutive* tasks the same value to group them into one
  feature branch. See [Feature branches](#feature-branches) for what that
  triggers.
- The Markdown body (Goal / Acceptance Criteria / Out of Scope / Implementation
  Notes) is sent to the model verbatim as the task description. The reviewer
  judges **only** the functional sections (Goal / Acceptance Criteria);
  Implementation Notes is advisory context, not an extra requirement.

Files named `TEMPLATE.md` and any starting with `_` or `.` are ignored. Duplicate
task `id`s are an error.

## Feature branches

`branch` is an opt-in, per-task field for grouping related tasks into one
feature instead of committing each of them straight onto whatever branch the
run started on. Give two or more **consecutive** tasks in the run the same
`branch:` value (e.g. `feature/search-box`) and the harness treats them as one
feature group:

- Before the group's first task runs, the harness checks out `branch`,
  branching it from the run's **starting** (base) branch. A task with no
  `branch` never triggers a checkout, so a run with no `branch` fields behaves
  exactly as before.
- Each task in the group still goes through the normal implement → verify →
  review → commit loop, on that branch, one task at a time.
- Once every task in the group has passed, the harness automatically:
  1. Appends a bullet per task to CHANGELOG.md's `## [Unreleased]` /
     `### Added` section (deterministic templating, not an agent call, so
     this step never gets skipped).
  2. Makes **one best-effort agent attempt** to bring README.md up to date,
     only touching it if the feature actually added something
     documentation-relevant — a no-op is the expected outcome for most
     features, not a failure.
  3. Commits whatever changed, then **merges `branch` back into the base
     branch** with a `--no-ff` merge commit.

Merging back into base is what lets features **stack**: because each feature
is forked from the base branch, landing one there means the next feature
builds on top of it — exactly what you want when task N+1 depends on task N's
code. The `--no-ff` always records a merge commit (even when a fast-forward
was possible), so each feature stays visible as its own branch in the history
graph. Feature branching requires the project directory to be a git repo with
a resolvable current branch. The merge stays **local** — the harness never
pushes or opens a pull request, so review and `git push` are up to you. A
failed merge (e.g. a conflict) **halts the run**: since every later feature
forks from base, continuing on an unmerged base would silently drop this
feature's work from the whole downstream stack.

This only kicks in for tasks that opt in with `branch:` — omit it (as most
tasks do) and a passed task is committed straight onto the run's starting
branch, same as before this feature existed.

## Configuration

### `.env` and precedence

Defaults can be set in a `.env` file so you don't repeat flags. Copy the
template and edit it:

```bash
cp .env.example .env
```

`.env` is loaded from the current working directory first, then from the repo
root. The loader never overwrites a variable already set in the real
environment. Precedence, highest first:

**explicit CLI flag → real (exported) environment variable → `.env` → built-in default**

`.env` is gitignored; `.env.example` is committed.

### Environment variables

Every value below is a *default* that a CLI flag can still override.

| Variable | CLI flag | Default | Purpose |
|----------|----------|---------|---------|
| `HARNESS_SPECS` | `--specs` | (required) | Task `.md` file or directory of them. |
| `HARNESS_PROJECT_DIR` | `--project-dir` | `.` | Root of the project the agent edits (any stack). |
| `HARNESS_STATE_DIR` | `--state-dir` | `<project-dir>/.harness` | Where `state.json` + logs are written. |
| `HARNESS_MODEL` | `--model` | `claude-opus-4-8` | Model for the acceptance-criteria **review** agent. |
| `HARNESS_CODING_MODEL` | `--coding-model` | `claude-sonnet-4-6` | Model used for the **coding** task. |
| `HARNESS_REVIEW` | `--no-review` | `1` (on) | Run the review agent after gates pass. Set `0` to skip it. |
| `HARNESS_REVIEW_PANEL` | `--review-panel` | `1` | Number of independent reviewers per attempt; verdict is PASS only on a majority PASS. `1` matches the single-reviewer behaviour. |
| `HARNESS_MAX_ATTEMPTS` | `--max-attempts` | `5` | Retries per task before the run halts. |
| `HARNESS_MAX_FAILURE_CHARS` | `--max-failure-chars` | `8000` | Chars of failing output fed back to the model on retry. |
| `HARNESS_AGENT_TIMEOUT` | `--agent-timeout` | `1800` | Hard cap (seconds) per Claude agent call; a wedged agent is killed. |
| `HARNESS_GATE_TIMEOUT` | `--gate-timeout` | `900` | Hard cap (seconds) per verification gate; a hung gate is killed. |
| `HARNESS_PERMISSION_MODE` | `--permission-mode` | `acceptEdits` | Passed to `claude --permission-mode` for the coder (auto-accepts file edits). |
| `HARNESS_REVIEW_PERMISSION_MODE` | `--review-permission-mode` | `plan` | Passed to `claude --permission-mode` for the read-only acceptance reviewer; must not allow edits. |
| `HARNESS_CLAUDE_BIN` | `--claude-bin` | `claude` | Path/name of the Claude Code binary. |
| `HARNESS_STACK` | `--stack` | `auto` | Force a stack profile, or auto-detect from marker files. |
| `HARNESS_PACKAGE_MANAGER` | `--package-manager` | `auto` | `node` stack only: force `npm`/`pnpm`/`yarn`/`bun`. |
| `HARNESS_MIN_COVERAGE` | `--min-coverage` | `0` | Minimum test-coverage %; a positive N adds a coverage-enforcing gate to the node/python profiles. `0` disables it. |
| `HARNESS_VERIFY` | `--verify` | (auto from stack) | Override default gates globally; `;;`-separated (or newlines). |
| `HARNESS_TELEGRAM` | `--telegram` / `--no-telegram` | `1` (on) | Mirror run output to a Telegram chat (only when a token **and** chat id are also set). |
| `HARNESS_TELEGRAM_TOKEN` | `--telegram-token` | (none) | Telegram bot token from @BotFather. |
| `HARNESS_TELEGRAM_CHAT_ID` | `--telegram-chat-id` | (none) | Telegram chat id to send the mirror to. |

### Command-line flags

CLI flags override env vars and `.env`. `--list` / `--dry-run` / `--allow-dirty`
are flag-only (no env var).

| Flag | Default | Purpose |
|------|---------|---------|
| `--specs` | (required) | Task file or directory of task files. |
| `--project-dir` | `.` | Root of the project the agent edits (any stack). |
| `--state-dir` | `<project-dir>/.harness` | Where state + logs are written. |
| `--model` | `claude-opus-4-8` | Model for the acceptance-criteria review agent. |
| `--coding-model` | `claude-sonnet-4-6` | Model used for the coding task. |
| `--no-review` | (review on) | Disable the review agent; pass on gates alone. |
| `--review-panel` | `1` | Independent reviewers per attempt; PASS only on a majority PASS. `1` = single reviewer. |
| `--max-attempts` | `5` | Retries per task before halting. |
| `--max-failure-chars` | `8000` | Chars of failing output fed back to the model on retry. |
| `--agent-timeout` | `1800` | Hard cap (seconds) per Claude agent call. |
| `--gate-timeout` | `900` | Hard cap (seconds) per verification gate. |
| `--allow-dirty` | (off) | Run even if the project's git tree has uncommitted changes. |
| `--permission-mode` | `acceptEdits` | Passed to `claude` for the coder (auto-accepts file edits). |
| `--review-permission-mode` | `plan` | Passed to `claude` for the read-only reviewer; must not allow edits. |
| `--claude-bin` | `claude` | Path/name of the Claude Code binary. |
| `--stack` | `auto` | Force a stack profile (`node`/`python`/`rust`/`go`/…) or auto-detect. |
| `--package-manager` | `auto` | `node` stack only: force `npm`/`pnpm`/`yarn`/`bun`. |
| `--min-coverage` | `0` | Minimum test-coverage %; adds a coverage gate for node/python. `0` disables it. |
| `--verify` | (auto) | Override default gates globally (repeatable). |
| `--telegram` / `--no-telegram` | (on when creds set) | Enable/disable mirroring run output to a Telegram chat. |
| `--telegram-token` | (none) | Telegram bot token (`HARNESS_TELEGRAM_TOKEN`). |
| `--telegram-chat-id` | (none) | Telegram chat id (`HARNESS_TELEGRAM_CHAT_ID`). |
| `--list` | — | List tasks + state and exit. |
| `--dry-run` | — | Show what would run (no model calls) and exit. |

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
   | `python` | `pyproject.toml` / `setup.py` / `setup.cfg` | `ruff check .`, `pytest` |
   | `rust` | `Cargo.toml` | `cargo fmt --check`, `cargo clippy --all-targets -- -D warnings`, `cargo test`, `cargo build` |
   | `go` | `go.mod` | `gofmt -l .`, `go vet ./...`, `go test ./...`, `go build ./...` |
   | `dotnet` | `*.sln` / `*.csproj` / `*.fsproj` | `dotnet build`, `dotnet test` |
   | `gradle` | `build.gradle[.kts]` | `./gradlew build`, `./gradlew test` |
   | `maven` | `pom.xml` | `mvn -B verify` |
   | `make` | `Makefile` | `make lint`, `make test` |

   The `node` package manager (`pnpm`/`yarn`/`bun`/`npm`) is detected from the
   lockfile; force it with `--package-manager`. Force a whole profile with
   `--stack` (skips detection).

   The `node`/`python` profiles also add gates **only when the project is
   already configured for them**: a type-check (`typecheck` script / `mypy` /
   `pyright`), a structure check (`dependency-cruiser` / `import-linter`), and a
   coverage gate when `--min-coverage` > 0. Absent that config they are skipped,
   so the defaults above are unchanged.
4. **Generic fallback** — no markers matched. The harness runs **no** gates and
   warns you to set `HARNESS_VERIFY` or per-task `verify:`.

To support a stack not listed above you don't touch any code — just set
`HARNESS_VERIFY` once in `.env` (or `verify:` per task).

> **Tests must exit, not watch.** The harness sets `CI=1` for gate commands,
> which makes JS test runners (Vitest / Jest / CRA) run once and exit. If your
> test script ignores `CI`, point the gate at a non-watch command (e.g.
> `vitest run`, `jest --ci`).

## Idempotency and resuming

A run is driven entirely by the specs — re-running with the same specs does no
duplicate work:

- State lives in `<project-dir>/.harness/state.json`, keyed by task `id`.
- A task is **skipped** if it already `passed` **and** its file content hash is
  unchanged.
- **Edit a task file** and only that task re-runs (its hash changed); unchanged,
  already-passed tasks stay skipped.
- A halted/failed task is **not** marked passed, so a later run resumes by
  retrying it (with a fresh set of attempts).

To force a full redo, delete `.harness/state.json` (or the whole `.harness/`
directory).

## Logs and state

Everything a human needs to review a run is under
`.harness/logs/<task-id>/<run>/`:

- `attempt-N.claude.log` — the prompt sent to the coder and its raw output.
- `attempt-N.verify-M.log` — each gate command's full output and exit code.
- `attempt-N.review.log` — the review agent's prompt, findings, and verdict.
- `attempt-N.commit.log` — the git-committer agent's output (on a passing attempt).

A per-task `attempts_log` summary is also kept in `state.json`.

## Telegram mirror

For long, unattended runs you can mirror the harness's terminal output to a
Telegram chat and watch progress from your phone. Everything the reporter prints
— the run header, per-task attempts, gate and review results, commits, and the
final summary — is teed to the chat (ANSI color stripped) and batched into
`<pre>` messages, flushed when the buffer fills, the output goes idle for a few
seconds, or the run ends.

It is **optional and best-effort**: local terminal output is unchanged (colors
and all), sending never blocks real work, and a send failure just prints one
warning and continues. Like the rest of the harness it is **stdlib-only**
(`urllib`) — no extra dependency.

The mirror activates **only when it is enabled *and* both credentials are set**
(`HARNESS_TELEGRAM=1`, the default, plus a bot token and a chat id). `--list`
never mirrors. Turn it off for a run with `--no-telegram` (or globally with
`HARNESS_TELEGRAM=0`).

### Setup

1. Message [@BotFather](https://t.me/BotFather), send `/newbot`, and copy the
   **bot token**.
2. Send your new bot any message, then open
   `https://api.telegram.org/bot<TOKEN>/getUpdates` and read your **chat id**
   from `result[].message.chat.id`.
3. Put both in `.env` (or pass `--telegram-token` / `--telegram-chat-id`):
   ```bash
   HARNESS_TELEGRAM_TOKEN=123456:ABC-DEF...
   HARNESS_TELEGRAM_CHAT_ID=987654321
   ```

A normal run then also streams to your phone:

```bash
python3 harness.py                 # mirrors when creds are present
python3 harness.py --no-telegram   # this run only: local output, no mirror
```

## Project layout

```text
harness-engineering/
├── harness.py                         # entry point (python3 harness.py ...)
├── harness_core/                      # implementation, one responsibility / file
│   ├── cli.py                         #   argument parsing + wiring
│   ├── config.py                      #   defaults, .env loading, Settings
│   ├── frontmatter.py                 #   YAML-frontmatter parser
│   ├── tasks.py                       #   Task model + spec loading
│   ├── state.py                       #   resumable, idempotent run state
│   ├── environment.py                 #   stack-profile detection + default gates
│   ├── commands.py                    #   shell execution with logging
│   ├── claude.py                      #   prompt building + headless invocation (coder)
│   ├── review.py                      #   acceptance-criteria review agent
│   ├── git.py                         #   per-task commits (git-committer agent)
│   ├── reporter.py                    #   color-aware wrapper for run output
│   ├── runner.py                      #   the per-task feedback loop
│   ├── telegram.py                    #   optional Telegram mirror of run output
│   └── _subprocess.py                 #   shared timeout-capped subprocess helper
├── .claude/skills/                    # bundled skills (create-tasks, release, ...)
├── tasks/
│   └── TEMPLATE.md                    # copy this to author new tasks
├── tests/                            # stdlib unittest tests
│   ├── test_claude.py                #   prompt building (conventions + attempt history)
│   ├── test_environment.py           #   stack detection + gate resolution
│   ├── test_feature_branch_workflow.py #   end-to-end: two-feature branch/docs/merge-back run
│   ├── test_git.py                   #   commit message + Spec trailer
│   ├── test_review.py                #   acceptance reviewer + panel verdict
│   ├── test_runner.py                #   the per-task feedback loop
│   ├── test_tasks.py                 #   spec loading + type/review mapping
│   └── test_telegram.py              #   Telegram mirror
├── docs/screenshots/                  # images used in this README
├── .env.example                       # copy to .env to set defaults
├── CHANGELOG.md                       # release history
├── LICENSE                            # MIT
└── README.md
```

## License

Released under the [MIT License](LICENSE) — free to use, modify, and
distribute, including commercially, as long as the copyright notice is kept.
