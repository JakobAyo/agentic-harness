# Coding Harness

> An idempotent, **agentic** coding harness that drives a headless coding
> agent through a list of specs — implement → verify → review → commit, one
> spec at a time, in any language.

The harness reads a folder of Markdown specs and, for each one, asks a
**coding agent** to implement the change. It then runs your verification gates
(lint → test → build) and has an **independent review agent on a different
model** confirm that *every* acceptance criterion is genuinely met. Any
failure — a gate or the review — is fed back to the coder and retried. The work
is committed only once both pass. It is **stack-agnostic**: the stack is
auto-detected (or you name the gates yourself), so a Node, Python, Rust, Go,
.NET, Java, or Make project all work with zero code changes.

The agent CLI itself is pluggable via a **driver** (`HARNESS_DRIVER`): the
default, `claude`, drives **Claude Code** (reviews with Opus 4.8, codes with
Sonnet 4.6); `pi` drives the [pi](https://pi.dev) headless coding agent,
defaulting to **DeepSeek** models. See [Choosing a
driver](#choosing-a-driver).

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
- [Writing specs](#writing-specs)
- [Feature branches](#feature-branches)
- [Configuration](#configuration)
  - [`.env` and precedence](#env-and-precedence)
  - [Choosing a driver](#choosing-a-driver)
  - [Environment variables](#environment-variables)
  - [Command-line flags](#command-line-flags)
- [Verification gates](#verification-gates)
- [Idempotency and resuming](#idempotency-and-resuming)
- [Logs and state](#logs-and-state)
- [Telemetry](#telemetry)
- [Telegram mirror](#telegram-mirror)
- [Project layout](#project-layout)
- [License](#license)

---

## Why this exists

Letting an agent loose on a whole backlog tends to fail in two ways: it either
declares victory without really finishing, or it quietly weakens a test to make
the build go green. This harness closes both gaps.

- **One spec at a time.** Each spec is implemented and committed on its own, so
  history stays readable and a failure halts the run instead of snowballing.
  Every commit carries a `Spec: <id>` trailer linking it back to its driving spec.
- **Two independent agents.** The coder writes; a separate reviewer on a
  *different model* judges the result against the acceptance criteria and is
  explicitly told to reject tautological tests, deleted tests, and loosened
  configs. Gates prove the code runs; the reviewer proves it's *right*.
- **Idempotent.** Re-running does no duplicate work — passed-and-unchanged specs
  are skipped, edited specs re-run, and a halted run resumes where it stopped.
- **Stack-agnostic & dependency-free.** Pure Python stdlib; the only
  stack-specific thing is "what commands prove a spec is done", which is just a
  list of shell strings.

## How it works

### Architecture

```mermaid
flowchart LR
    subgraph inputs[Inputs]
        SPECS["specs/*.md<br/>frontmatter + body"]
        ENVF[".env / env vars<br/>+ CLI flags"]
        PROJ["target project<br/>any stack"]
    end

    subgraph core["harness_core"]
        CLI["cli.py<br/>parse + wire"]
        CFG["config.py<br/>Settings"]
        SPECMOD["specs.py<br/>frontmatter.py"]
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
    SPECS --> SPECMOD --> CLI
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
`config.py` resolves `Settings` from defaults / `.env` / flags, `specs.py` +
`frontmatter.py` load the specs, `environment.py` detects the stack and its
default gates, and `runner.py` drives the per-spec loop — calling out to the
coder (`claude.py`), the gates (`commands.py`), the reviewer (`review.py`), and
the committer (`git.py`), while `state.py` persists progress and `reporter.py`
renders everything you see in the terminal.

### The feedback loop

For each spec, up to `--max-attempts` (default **5**) times:

```mermaid
flowchart TD
    START([next spec]) --> SKIP{passed and<br/>spec unchanged?}
    SKIP -- yes --> SKIPPED[/skip/] --> NEXT([continue])
    SKIP -- no --> ATTEMPT["attempt n of max-attempts"]
    ATTEMPT --> CODE["coder implements the spec<br/>Sonnet 4.6"]
    CODE --> GATES["run all gates<br/>collect every failure"]
    GATES -->|any gate fails| FB["aggregate failure output"]
    GATES -->|all pass| STRUCT{structure gate on<br/>and spec has ## Files?}
    STRUCT -- no --> REVIEW{review enabled?}
    STRUCT -- yes --> SGATE["structure gate: diff plan<br/>vs changeset, agent<br/>adjudicates disagreements"]
    SGATE -->|FAIL| FB
    SGATE -->|PASS| REVIEW
    REVIEW -- no --> COMMIT
    REVIEW -- yes --> JUDGE["reviewer checks every<br/>acceptance criterion<br/>Opus 4.8"]
    JUDGE -->|FAIL| FB
    JUDGE -->|PASS| COMMIT[["commit one change<br/>git-committer"]]
    FB --> MORE{attempts left?}
    MORE -- yes --> ATTEMPT
    MORE -- no --> HALT([halt the run])
    COMMIT --> PASSED[/spec passed/] --> NEXT
```

Feedback from *every* failed attempt is fed back into the next attempt's prompt
(older attempts condensed, the most recent in full), so the coder fixes the
*actual* problem without repeating a fix that already failed. If a
spec is still failing after the last attempt, the run **halts** so a human can
look — later specs do not run. The review agent is **read-only**: it inspects and
judges, it never edits. Disable it with `--no-review` / `HARNESS_REVIEW=0` to
fall back to gates-only passing, or skip it for a single spec by marking that
spec `type: chore`.

A spec also aborts early, before `--max-attempts` is reached, if the coder
visibly **stalls**: 3 consecutive attempts that each changed zero files and
repeated (near-)identically the previous attempt's failure report. This is
reported distinctly (`STALL`, not the generic "exhausted every attempt") so a
human scanning run output can tell a stuck coder — retrying the same failing
diff for no gain — from one that kept trying different things and simply ran
out of attempts.

Between the gates and the acceptance review sits the **structure gate**: when a
spec declares a `## Files` plan, the harness deterministically diffs that plan's
`ADD`/`MODIFY`/`DELETE`/`RENAME` tags against the coder's actual changeset and,
only if they disagree, has a read-only agent decide whether the coder truly
followed it — editing the tagged files in place rather than creating a duplicate
or silently restructuring. A FAIL feeds back like any other failure. It is on by
default; disable it with `--no-structure-gate` / `HARNESS_STRUCTURE_GATE=0`, and
it is a no-op for specs without a `## Files` section (and for `type: chore`).

### Baseline gates

Before a spec's very first attempt, if the project's git tree is clean, the
harness runs that spec's gates once, unattended, to measure which of them are
already failing — a **baseline**. From then on, only a gate that was green at
baseline and later fails counts against an attempt; a gate that was already
red before the coder touched anything never does, even though it still runs
every attempt (so a coder that happens to fix it gets credit, and a genuine
regression on top of it is still caught). This is what stops a spec from
burning every attempt on a broken ESLint invocation or a pre-existing test
failure that has nothing to do with the spec.

The baseline is taken once per spec, before its first attempt — never shared
across specs, never re-measured between a spec's own attempts. Pre-existing
failures are printed to you the moment the baseline is taken, and any failure
report the coder receives lists them separately, marked as already broken and
not its job to fix, so it doesn't try to fix or weaken them. When the tree is
dirty at spec start, no baseline is taken — you're told why, and every gate
failure counts exactly as it always has. It's on by default; disable it with
`--no-baseline-gates` / `HARNESS_BASELINE_GATES=0` to restore that exact
today's-behaviour gating.

### One attempt, step by step

```mermaid
sequenceDiagram
    participant R as runner
    participant C as coder (Sonnet 4.6)
    participant G as gates
    participant V as reviewer (Opus 4.8)
    participant Git as git-committer
    R->>C: prompt = spec + gates + any prior failure
    C-->>R: edits files in the project
    R->>G: run lint / test / build
    alt any gate fails
        G-->>R: aggregated non-zero exits + output
        R->>C: retry with failure feedback
    else all gates pass
        G-->>R: all exit 0
        opt spec has a ## Files plan
            R->>V: structure gate — diff plan vs changeset (read-only)
            alt plan not followed
                V-->>R: findings
                R->>C: retry with structure feedback
            end
        end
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

**`--list`** — every spec and its current state (`pending` / `passed` /
`failed` / `changed`), no model calls:

![harness --list](docs/screenshots/01-list.png)

**`--dry-run`** — the resolved run header (project, models, detected stack,
state dir) plus exactly what would run and with which gates. Still no model
calls:

![harness --dry-run](docs/screenshots/02-dry-run.png)

**A real run** — the per-spec loop in action: the coder finishes, each gate is
checked, the acceptance review runs, the change is committed, and a summary table
closes the run:

![a live harness run](docs/screenshots/03-run.png)

## Requirements

- **Python 3.8+** (stdlib only — nothing to `pip install`).
- The active driver's CLI, installed and authenticated (the harness preflights
  it with `--version` and exits early if it can't run):
  - `claude` (default) — **[Claude Code
    CLI](https://docs.claude.com/en/docs/claude-code)**; `claude --version`
    must work.
  - `pi` — `npm i -g @earendil-works/pi-coding-agent`, plus a `DEEPSEEK_API_KEY`
    (or `pi /login`) to authenticate the default DeepSeek models; `pi --version`
    must work.
- A project in **any language** whose verification gates (lint / test / build,
  or whatever you configure) are runnable from its root.
- **git** (optional but recommended) — when the project dir is a git repo, each
  passed spec is committed; otherwise commits are skipped.

## Quick start

```bash
# 0. Clone the repo (it runs in place — no install step).
git clone https://github.com/JakobAyo/agentic-harness.git
cd agentic-harness

# 1. List specs and their current state (no model calls).
python3 harness.py --specs ./specs --project-dir /path/to/project --list

# 2. Dry run: parse specs, show what would run and with which gates (no model calls).
python3 harness.py --specs ./specs --project-dir /path/to/project --dry-run

# 3. Real run.
python3 harness.py --specs ./specs --project-dir /path/to/project
```

`--specs` accepts a **directory** of spec files (run in sorted filename order —
use numeric prefixes like `001-`, `002-`) or a **single** `.md` file (one spec).

Set `HARNESS_SPECS` and `HARNESS_PROJECT_DIR` in a `.env` (see
[Configuration](#configuration)) and a run is just:

```bash
python3 harness.py
```

> **Clean tree required.** If the target project is a git repo with uncommitted
> changes, the harness refuses to start (the first spec's commit would sweep them
> up). Commit/stash them, or pass `--allow-dirty`.

## Writing specs

Each spec is one Markdown file with YAML frontmatter. Copy
[`specs/TEMPLATE.md`](specs/TEMPLATE.md):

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

- **`id`** — stable identifier used for state tracking. Keep it unique and don't
  recycle it. (Falls back to the filename stem if omitted.)
- **`title`** — short imperative title; also used in the commit message.
- **`type`** — optional `feat` / `fix` / `chore` / `debug`. Only `chore` skips
  the acceptance reviewer (gates-only); every other value, an unrecognised one,
  or omitting the key runs it. `--no-review` / `HARNESS_REVIEW=0` still overrides
  this globally.
- **`verify`** — per-spec gate override. Omit it to use the harness defaults.
  Every listed command must exit `0` for the spec to pass.
- **`branch`** — optional feature-branch name (e.g. `feature/search-box`).
  Give two or more *consecutive* specs the same value to group them into one
  feature branch. See [Feature branches](#feature-branches) for what that
  triggers.
- The Markdown body (Goal / Acceptance Criteria / Out of Scope / Implementation
  Notes) is sent to the coder verbatim as the spec description. The acceptance
  reviewer and the structure gate each see only the `##` sections they
  actually judge — Goal / Acceptance Criteria / Out of Scope for the reviewer,
  Goal / Files for the structure gate — instead of the full body; Implementation
  Notes is advisory context for the coder, never sent to either reviewer. If a
  spec's required section (Acceptance Criteria, or Files for the structure
  gate) isn't found under a recognised heading, the full body is sent instead
  so a criterion can't silently go unjudged.

Files named `TEMPLATE.md` and any starting with `_` or `.` are ignored. Duplicate
spec `id`s are an error.

## Feature branches

`branch` is an opt-in, per-spec field for grouping related specs into one
feature instead of committing each of them straight onto whatever branch the
run started on. Give two or more **consecutive** specs in the run the same
`branch:` value (e.g. `feature/search-box`) and the harness treats them as one
feature group:

- Before the group's first spec runs, the harness checks out `branch`,
  branching it from the run's **starting** (base) branch. A spec with no
  `branch` never triggers a checkout, so a run with no `branch` fields behaves
  exactly as before.
- Each spec in the group still goes through the normal implement → verify →
  review → commit loop, on that branch, one spec at a time.
- Once every spec in the group has passed, the harness automatically:
  1. Appends a bullet per spec to CHANGELOG.md's `## [Unreleased]` /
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
builds on top of it — exactly what you want when spec N+1 depends on spec N's
code. The `--no-ff` always records a merge commit (even when a fast-forward
was possible), so each feature stays visible as its own branch in the history
graph. Feature branching requires the project directory to be a git repo with
a resolvable current branch. The merge stays **local** — the harness never
pushes or opens a pull request, so review and `git push` are up to you. A
failed merge (e.g. a conflict) **halts the run**: since every later feature
forks from base, continuing on an unmerged base would silently drop this
feature's work from the whole downstream stack.

This only kicks in for specs that opt in with `branch:` — omit it (as most
specs do) and a passed spec is committed straight onto the run's starting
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

### Choosing a driver

`HARNESS_DRIVER` (or `--driver`) selects the CLI that runs the coder and
reviewer agents. Everything else — the feedback loop, gates, review, structure
gate, commits — behaves identically regardless of driver.

| Driver | Agent CLI | Review model default | Coding model default | Skills delivered under | "Read-only" is expressed as |
|--------|-----------|----------------------|-----------------------|-------------------------|------------------------------|
| `claude` (default) | [Claude Code](https://docs.claude.com/en/docs/claude-code) | `claude-opus-4-8` | `claude-sonnet-4-6` | `<project-dir>/.claude/skills` | `--permission-mode plan` |
| `pi` | [pi](https://pi.dev) | `deepseek/deepseek-v4-pro` | `deepseek/deepseek-v4-flash` | `<project-dir>/.pi/skills` | `--tools` read-only allowlist |

`HARNESS_MODEL` / `HARNESS_CODING_MODEL` override either driver's default
models — leave them unset to get the active driver's own defaults (switching
`HARNESS_DRIVER` without also pinning a model moves you to the new driver's
defaults, not a stale Claude model). The `pi` driver has no interactive
permission prompts — in print mode (`pi -p`) it runs its tools unattended — so
where the `claude` driver expresses "who may edit" via
`--permission-mode`/`--review-permission-mode`, `pi` uses a `--tools`
allowlist via `HARNESS_CODER_TOOLS` (coder, empty = pi's built-in tools) and
`HARNESS_REVIEW_TOOLS` (reviewer, default `read,grep,find,ls`, must stay
read-only). Each driver's binary is independently configurable
(`HARNESS_CLAUDE_BIN` / `HARNESS_PI_BIN`) so you can preconfigure both and
switch drivers with just `HARNESS_DRIVER`.

### Environment variables

Every value below is a *default* that a CLI flag can still override.

| Variable | CLI flag | Default | Purpose |
|----------|----------|---------|---------|
| `HARNESS_SPECS` | `--specs` | (required) | Spec `.md` file or directory of them. |
| `HARNESS_PROJECT_DIR` | `--project-dir` | `.` | Root of the project the agent edits (any stack). |
| `HARNESS_STATE_DIR` | `--state-dir` | `<project-dir>/.harness` | Where `state.json` + logs are written. |
| `HARNESS_TELEMETRY_DIR` | `--telemetry-dir` | OS-appropriate per-machine data dir | Central directory for local diagnostic run data, shared across projects. See [Telemetry](#telemetry). |
| `HARNESS_DRIVER` | `--driver` | `claude` | Backend that invokes the coding agent: `claude` or `pi`. See [Choosing a driver](#choosing-a-driver). |
| `HARNESS_MODEL` | `--model` | active driver's default | Model for the acceptance-criteria **review** agent. |
| `HARNESS_CODING_MODEL` | `--coding-model` | active driver's default | Model used for the **coding** itself. |
| `HARNESS_REVIEW` | `--no-review` | `1` (on) | Run the review agent after gates pass. Set `0` to skip it. |
| `HARNESS_REVIEW_PANEL` | `--review-panel` | `1` | Number of independent reviewers per attempt; verdict is PASS only on a majority PASS. `1` matches the single-reviewer behaviour. A spec's frontmatter `review_panel` overrides this (and the CLI flag) for that spec only — size it to the spec's complexity/risk, and prefer an odd number to avoid ties. |
| `HARNESS_STRUCTURE_GATE` | `--no-structure-gate` | `1` (on) | Enforce the spec's `## Files` plan after gates pass (diff + agent adjudication). Set `0` to skip. No-op for specs without a `## Files` section. |
| `HARNESS_BASELINE_GATES` | `--no-baseline-gates` | `1` (on) | Before a spec's first attempt, on a clean tree, run its gates once to measure pre-existing failures so they never count against this spec. See [Baseline gates](#baseline-gates). Set `0` to restore today's gating exactly. |
| `HARNESS_MAX_ATTEMPTS` | `--max-attempts` | `5` | Retries per spec before the run halts. |
| `HARNESS_MAX_FAILURE_CHARS` | `--max-failure-chars` | `8000` | Chars of failing output fed back to the model on retry. |
| `HARNESS_AGENT_TIMEOUT` | `--agent-timeout` | `1800` | Hard cap (seconds) per Claude agent call; a wedged agent is killed. |
| `HARNESS_GATE_TIMEOUT` | `--gate-timeout` | `900` | Hard cap (seconds) per verification gate; a hung gate is killed. |
| `HARNESS_DEBUG` | `--debug` | `0` (off) | Run every agent step — coder, acceptance reviewer(s), structure reviewer — in a new interactive terminal seeded with the same prompt, instead of headless/captured. The session is recorded to a transcript alongside the step's log; the harness blocks until the session exits, then recovers the agent's real exit status from inside the terminal and reads the transcript back exactly as it would headless output, so a reviewer's `VERDICT:` line is honoured. Falls back to an uncaptured launch (today's coarser exit-code-only signal) if no session recorder (`script`, from util-linux) is installed. |
| `TERMINAL` (no `HARNESS_` prefix) | (none) | `x-terminal-emulator` | Terminal emulator debug mode launches, invoked as `$TERMINAL -e <cmd>` (xterm, urxvt, alacritty, kitty, konsole, ...). |
| `HARNESS_DEBUG_CONFIRM` | `--debug-confirm` | `0` (off) | With `HARNESS_DEBUG` on: when a reviewer step (acceptance or structure) emits no usable `VERDICT:` line, prompt on the harness's own terminal for pass/fail instead of treating it as not-met. Only prompts when debug mode is on and the harness's own stdin is a real TTY (never in an unattended run); an explicit PASS/FAIL is never second-guessed. |
| `HARNESS_PERMISSION_MODE` | `--permission-mode` | `acceptEdits` | `claude` driver only: passed to `claude --permission-mode` for the coder (auto-accepts file edits). |
| `HARNESS_REVIEW_PERMISSION_MODE` | `--review-permission-mode` | `plan` | `claude` driver only: passed to `claude --permission-mode` for the read-only acceptance reviewer; must not allow edits. |
| `HARNESS_CLAUDE_BIN` | `--claude-bin` | `claude` | Path/name of the Claude Code binary. |
| `HARNESS_CODER_TOOLS` | `--coder-tools` | (empty) | `pi` driver only: `pi --tools` allowlist for the coder. Empty keeps pi's built-in tools. |
| `HARNESS_REVIEW_TOOLS` | `--review-tools` | `read,grep,find,ls` | `pi` driver only: `pi --tools` allowlist for the read-only acceptance reviewer; must not allow edits. |
| `HARNESS_PI_BIN` | `--pi-bin` | `pi` | Path/name of the pi binary. |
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
| `--specs` | (required) | Spec file or directory of spec files. |
| `--project-dir` | `.` | Root of the project the agent edits (any stack). |
| `--state-dir` | `<project-dir>/.harness` | Where state + logs are written. |
| `--telemetry-dir` | OS-appropriate per-machine data dir | Central directory for local diagnostic run data, shared across projects (`HARNESS_TELEMETRY_DIR`). See [Telemetry](#telemetry). |
| `--driver` | `claude` | Backend that invokes the coding agent: `claude` or `pi`. |
| `--model` | active driver's default | Model for the acceptance-criteria review agent. |
| `--coding-model` | active driver's default | Model used for the coding itself. |
| `--no-review` | (review on) | Disable the review agent; pass on gates alone. |
| `--review-panel` | `1` | Independent reviewers per attempt; PASS only on a majority PASS. `1` = single reviewer. A spec's frontmatter `review_panel` overrides this for that spec only — prefer an odd number to avoid ties. |
| `--no-structure-gate` | (gate on) | Disable the `## Files` structure gate. No-op for specs without a `## Files` section. |
| `--no-baseline-gates` | (baseline on) | Disable the pre-attempt baseline gate run (`HARNESS_BASELINE_GATES=0`). See [Baseline gates](#baseline-gates). |
| `--max-attempts` | `5` | Retries per spec before halting. |
| `--max-failure-chars` | `8000` | Chars of failing output fed back to the model on retry. |
| `--agent-timeout` | `1800` | Hard cap (seconds) per Claude agent call. |
| `--gate-timeout` | `900` | Hard cap (seconds) per verification gate. |
| `--debug` | (off) | Run every agent step in a new interactive terminal seeded with the same prompt, instead of headless/captured (or set `HARNESS_DEBUG=1`); the session is captured and read back exactly like headless output, so verdicts still work. |
| `--debug-confirm` | (off) | With `--debug`: when a reviewer step emits no usable verdict, prompt on the harness's own terminal for pass/fail instead of treating it as not-met (or set `HARNESS_DEBUG_CONFIRM=1`). No-op outside debug mode or when the harness's stdin isn't a TTY. |
| `--allow-dirty` | (off) | Run even if the project's git tree has uncommitted changes. |
| `--permission-mode` | `acceptEdits` | `claude` driver only: passed to `claude` for the coder (auto-accepts file edits). |
| `--review-permission-mode` | `plan` | `claude` driver only: passed to `claude` for the read-only reviewer; must not allow edits. |
| `--claude-bin` | `claude` | Path/name of the Claude Code binary. |
| `--coder-tools` | (empty) | `pi` driver only: `pi --tools` allowlist for the coder. Empty keeps pi's built-in tools. |
| `--review-tools` | `read,grep,find,ls` | `pi` driver only: `pi --tools` allowlist for the read-only reviewer; must not allow edits. |
| `--pi-bin` | `pi` | Path/name of the pi binary. |
| `--stack` | `auto` | Force a stack profile (`node`/`python`/`rust`/`go`/…) or auto-detect. |
| `--package-manager` | `auto` | `node` stack only: force `npm`/`pnpm`/`yarn`/`bun`. |
| `--min-coverage` | `0` | Minimum test-coverage %; adds a coverage gate for node/python. `0` disables it. |
| `--verify` | (auto) | Override default gates globally (repeatable). |
| `--telegram` / `--no-telegram` | (on when creds set) | Enable/disable mirroring run output to a Telegram chat. |
| `--telegram-token` | (none) | Telegram bot token (`HARNESS_TELEGRAM_TOKEN`). |
| `--telegram-chat-id` | (none) | Telegram chat id (`HARNESS_TELEGRAM_CHAT_ID`). |
| `--list` | — | List specs + state and exit. |
| `--dry-run` | — | Show what would run (no model calls) and exit. |

## Verification gates

Gates are the commands that prove a spec is done — every one must exit `0`. They
are resolved with this precedence (highest first):

1. **Per-spec `verify:`** in a spec's frontmatter.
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
   warns you to set `HARNESS_VERIFY` or per-spec `verify:`.

To support a stack not listed above you don't touch any code — just set
`HARNESS_VERIFY` once in `.env` (or `verify:` per spec).

> **Tests must exit, not watch.** The harness sets `CI=1` for gate commands,
> which makes JS test runners (Vitest / Jest / CRA) run once and exit. If your
> test script ignores `CI`, point the gate at a non-watch command (e.g.
> `vitest run`, `jest --ci`).

## Idempotency and resuming

A run is driven entirely by the specs — re-running with the same specs does no
duplicate work:

- State lives in `<project-dir>/.harness/state.json`, keyed by spec `id`.
- A spec is **skipped** if it already `passed` **and** its file content hash is
  unchanged.
- **Edit a spec file** and only that spec re-runs (its hash changed); unchanged,
  already-passed specs stay skipped.
- A halted/failed spec is **not** marked passed, so a later run resumes by
  retrying it (with a fresh set of attempts).

To force a full redo, delete `.harness/state.json` (or the whole `.harness/`
directory).

## Logs and state

Everything a human needs to review a run is under
`.harness/logs/<spec-id>/<run>/`:

- `attempt-N.claude.log` — the prompt sent to the coder and its raw output.
- `attempt-N.verify-M.log` — each gate command's full output and exit code.
- `attempt-N.review.log` — the review agent's prompt, findings, and verdict.
- `attempt-N.commit.log` — the git-committer agent's output (on a passing attempt).
- `attempt-N.diff` — the coder's working-tree diff for that attempt. Also
  copied into the spec's [telemetry](#telemetry) bundle.

A per-spec `attempts_log` summary is also kept in `state.json`.

## Telemetry

The harness keeps a local, per-machine record of its own runs, separate from
the target project's git tree, so bugs and performance problems in the harness
itself can be diagnosed after the fact. Telemetry is **local-only, always on
for now, and never uploaded anywhere** — it exists purely for the harness's own
diagnostics. A future version will add a single opt-in prompt before the code
is shared more widely; until then every run is recorded unconditionally.

### Where it lands

Default root, resolved once at run start:

| Platform | Default location |
|----------|-------------------|
| Linux / other | `$XDG_DATA_HOME/agentic-harness/telemetry`, or `~/.local/share/agentic-harness/telemetry` when `XDG_DATA_HOME` is unset. |
| macOS | `~/Library/Application Support/agentic-harness/telemetry` |
| Windows | `%LOCALAPPDATA%\agentic-harness\telemetry`, or `~\AppData\Local\agentic-harness\telemetry` when `LOCALAPPDATA` is unset. |

Override with `HARNESS_TELEMETRY_DIR` or `--telemetry-dir` (flag wins over env
var); a relative value resolves against the current working directory. This
one root is shared across every project the harness is run on.

### Layout

```text
<telemetry-root>/
  README.md                          -- regenerated on every run
  <project-slug>/
    <spec-id>/
      <run-id>/
        events.jsonl                 -- one JSON object per line (see below)
        logs/                        -- copy of .harness/logs/<spec-id>/<run>/:
                                         coder/verify/structure/review/commit
                                         logs, .session.log transcripts,
                                         attempt-N.diff
        spec.md                      -- the spec text as run
        state-record.json            -- this spec's state.json entry
        settings.json                -- effective settings for this spec
    _runs/
      <run-id>/
        events.jsonl                 -- events emitted outside any spec
                                         (preflight, run-level errors, ...)
        run.json                     -- run-level summary: argv, cwd, planned
                                         spec ids, settings snapshot (incl.
                                         gates_by_spec: each planned spec's
                                         actual gate list), exit code
        crash.json                   -- present only if the run crashed
  index.jsonl                        -- one line per finalised spec bundle,
                                         across every project
```

`<project-slug>` is `<directory-name>-<8 hex chars of sha256(abs path)>`, so two
differently-located projects that happen to share a directory name never
collide. `<run-id>` is `<UTC timestamp>-<6 hex chars>`, one per harness
invocation.

### Event types

Each line in an `events.jsonl` is one JSON object with envelope fields
(`schema_version`, `event_type`, `timestamp`, `run_id`, `harness_version`,
`driver`, `project_slug`, `spec_id`, `spec_content_hash`, `attempt`, `stage`)
plus event-specific fields:

| Event | Description |
|-------|-------------|
| `agent_call` | One coder/review/commit agent invocation (model, stage, ok, timed out). |
| `gate_run` | One verification gate command's result (exit code, duration, output size). |
| `verdict` | One acceptance-review panel member's PASS/FAIL verdict for an attempt. |
| `attempt_end` | One spec attempt finished, pass or fail, plus no-progress loop signals. |
| `spec_outcome` | A spec's final outcome for the run (status, attempts used, commit). |
| `run_crash` | The run stopped on an unhandled error; see `crash.json`. |

`attempt_end`'s loop signals help spot a spec stuck failing the same way
attempt after attempt:

- `identical_to_previous` — this attempt's (normalised) failure report hashes
  identically to the previous attempt's, i.e. the coder made no visible
  difference to the failure.
- `failure_similarity_to_previous` — a `0.0`–`1.0` similarity ratio between
  this attempt's and the previous attempt's normalised failure report (`None`
  on the first attempt or a passing one).
- `files_changed_by_coder` — number of files the coder step itself touched in
  the working tree, measured before/after that step only (not the gates).

### What's in a bundle

A spec's bundle (`<slug>/<spec-id>/<run-id>/`) is self-contained and contains
the **full** agent prompts and transcripts (coder, structure reviewer,
acceptance reviewer(s), committer), the target project's per-attempt diffs
(i.e. its source code changes), and full gate command output. Telegram
credentials (`--telegram-token`/`--telegram-chat-id` and their values) are
never written anywhere in telemetry — `run.json`'s `argv` has them redacted.

### Feeding it to an AI

Everything here is plain JSON, JSONL, or text — no binary formats, nothing to
decode. `index.jsonl` at the telemetry root is the entry point: one line per
finalised spec bundle, across every project, with the `bundle_path` to open
next. Useful questions to ask an AI pointed at this directory:

- Which specs failed with the same (or near-identical) failure report across
  multiple attempts — i.e. `identical_to_previous`/a high
  `failure_similarity_to_previous` — suggesting the coder is stuck?
- Are there any `crash.json` files, and what do their tracebacks say?
- Which `gate_run`/`agent_call` events took the longest, across specs or runs?
- Where did the acceptance reviewers in a panel disagree (`verdict` events
  with the same `attempt` but different `passed` values)?

## Telegram mirror

For long, unattended runs you can mirror the harness's terminal output to a
Telegram chat and watch progress from your phone. Everything the reporter prints
— the run header, per-spec attempts, gate and review results, commits, and the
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
│   ├── specs.py                       #   Spec model + spec loading
│   ├── state.py                       #   resumable, idempotent run state
│   ├── environment.py                 #   stack-profile detection + default gates
│   ├── commands.py                    #   shell execution with logging
│   ├── driver.py                      #   the driver seam: claude + pi backends
│   ├── skills.py                      #   delivers bundled skills to the active driver's dir
│   ├── claude.py                      #   prompt building + headless invocation (coder)
│   ├── review.py                      #   acceptance-criteria review agent
│   ├── git.py                         #   per-spec commits (git-committer agent)
│   ├── reporter.py                    #   color-aware wrapper for run output
│   ├── runner.py                      #   the per-spec feedback loop
│   ├── telegram.py                    #   optional Telegram mirror of run output
│   └── _subprocess.py                 #   shared timeout-capped subprocess helper
├── .claude/skills/                    # bundled skills (create-specs, release, ...) -- .pi/skills under the pi driver
├── specs/
│   └── TEMPLATE.md                    # copy this to author new specs
├── tests/                            # stdlib unittest tests
│   ├── test_claude.py                #   prompt building (conventions + attempt history)
│   ├── test_config.py                #   env-var/driver default resolution
│   ├── test_driver.py                #   claude + pi driver command building/parsing
│   ├── test_environment.py           #   stack detection + gate resolution
│   ├── test_feature_branch_workflow.py #   end-to-end: two-feature branch/docs/merge-back run
│   ├── test_git.py                   #   commit message + Spec trailer
│   ├── test_review.py                #   acceptance reviewer + panel verdict
│   ├── test_runner.py                #   the per-spec feedback loop
│   ├── test_specs.py                 #   spec loading + type/review mapping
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
