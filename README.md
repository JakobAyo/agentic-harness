# agentic-harness

[![CI](https://github.com/JakobAyo/agentic-harness/actions/workflows/ci.yml/badge.svg)](https://github.com/JakobAyo/agentic-harness/actions/workflows/ci.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Latest release](https://img.shields.io/github/v/release/JakobAyo/agentic-harness)](https://github.com/JakobAyo/agentic-harness/releases)

**A stdlib-only Python CLI that drives a headless coding agent (Claude Code or
pi) through a folder of Markdown specs — implement → verify → review → commit,
one spec at a time, in any language.**

Letting an agent loose on a whole backlog tends to fail in two ways: it
declares victory without really finishing, or it quietly weakens a test to
turn the build green. This harness closes both gaps:

- **Spec loop with hard gates.** For each spec the coder implements the change,
  then your lint / test / build gates must all exit `0`. Every failure is fed
  back and retried (default 5 attempts); a spec that still fails halts the run.
- **Independent acceptance review.** A read-only reviewer on a *different model*
  (or a panel of them that must all agree) checks every acceptance criterion and
  rejects tautological tests, deleted tests and loosened configs. Gates prove
  the code runs; the reviewer proves it's *right*.
- **Git-native and idempotent.** One commit per spec with a `Spec: <id>`
  trailer; opt-in feature branches merged back `--no-ff` with a CHANGELOG
  entry. Re-runs skip passed, unchanged specs and resume where a run stopped.
- **Stack-agnostic, zero dependencies.** Auto-detects Node, Python, Rust, Go,
  .NET, Gradle, Maven and Make gates — or you name them. Pure Python stdlib.
- **Built for unattended runs.** Optional Telegram mirror of the live output,
  and local-only run telemetry for diagnosing the harness itself.

![A live harness run](docs/screenshots/03-run.png)

## Contents

- [Install](#install)
- [Quickstart](#quickstart)
- [How it works](#how-it-works)
- [Baseline gates](#baseline-gates)
- [Choosing a driver](#choosing-a-driver)
- [Security model](#security-model)
- [Documentation](#documentation)
- [Development](#development)
- [License](#license)

## Install

Requires **Python 3.9+**, **git** (recommended — without it nothing is
committed), and the active driver's CLI, installed and authenticated: the
[Claude Code CLI](https://docs.claude.com/en/docs/claude-code) (`claude`,
default) or [pi](https://pi.dev) (`npm i -g @earendil-works/pi-coding-agent`,
plus `DEEPSEEK_API_KEY` or `pi /login`). The harness preflights the driver with
`--version` and exits early if it can't run. There are no runtime Python
dependencies.

```bash
# Option A: install the `harness` command
pipx install git+https://github.com/JakobAyo/agentic-harness

# Option B: from a clone (editable; '.[dev]' adds pytest + ruff)
git clone https://github.com/JakobAyo/agentic-harness.git
cd agentic-harness
pip install -e .            # or: pip install -e '.[dev]'

# Option C: no install at all -- run straight from a clone
python harness.py --help
```

## Quickstart

```bash
# 1. Write specs (copy specs/TEMPLATE.md), e.g. specs/001-slugify.md

# 2. List specs and their state -- no model calls
harness --specs ./specs --project-dir /path/to/project --list

# 3. Dry run: resolved settings, detected stack and gates -- no model calls
harness --specs ./specs --project-dir /path/to/project --dry-run

# 4. Real run
harness --specs ./specs --project-dir /path/to/project
```

(From a clone without installing, replace `harness` with `python harness.py`.)
Put `HARNESS_SPECS` / `HARNESS_PROJECT_DIR` in a `.env` (see
[Configuration](docs/configuration.md)) and a run is just `harness`.

A minimal spec:

```markdown
---
id: S-001
title: Add a slugify() helper to texttools
verify:                 # optional -- omit to use the auto-detected gates
  - python3 -m pytest tests/test_slugify.py
---

## Goal (functional)
Add `slugify(text)` that lowercases and hyphenates a title.

## Acceptance Criteria (functional)
- [ ] `slugify("Hello World")` returns `"hello-world"`
- [ ] A test covers the new behaviour
```

> **Clean tree required.** If the target project is a git repo with uncommitted
> changes, the harness refuses to start (the first spec's commit would sweep
> them up). Commit/stash them, or pass `--allow-dirty`.

See [Writing specs](docs/writing-specs.md) for every frontmatter field and
[Terminal views](docs/architecture.md#terminal-views) for `--list` /
`--dry-run` screenshots.

## How it works

```mermaid
flowchart LR
    S([next spec]) --> C["coder implements"]
    C --> G{"gates<br/>lint / test / build"}
    G -- fail --> F["failure feedback"]
    G -- pass --> SG{"structure gate<br/>(## Files plan)"}
    SG -- fail --> F
    SG -- pass --> R{"acceptance review<br/>panel, read-only"}
    R -- fail --> F
    R -- pass --> K[["commit<br/>Spec: id trailer"]]
    F -- attempts left --> C
    F -- exhausted / stalled --> H([halt run])
```

Feedback from every failed attempt goes into the next prompt (older attempts
condensed, the latest in full). A spec stops early with `STALL` when the coder
makes no change and repeats the same failure three times. State lives in
`<project-dir>/.harness/state.json`; per-attempt prompts, gate output, review
verdicts and diffs are under `.harness/logs/`. The harness adds `.harness/` to
the project's `.git/info/exclude`, so run logs are never committed.

Specs that share a `branch:` value form a feature branch, forked from the
branch you started on and merged back `--no-ff` (locally — nothing is pushed)
once all its specs pass. Full details: [Architecture](docs/architecture.md).

## Baseline gates

Before a spec's first attempt on a clean tree, the harness runs its gates once
to record which already fail. Only a gate that was green at baseline and later
fails counts against the coder, so a pre-existing broken test can't burn every
attempt — and the coder is told those failures are not its job. Disable with
`--no-baseline-gates` / `HARNESS_BASELINE_GATES=0`.
[More](docs/architecture.md#baseline-gates).

## Choosing a driver

`HARNESS_DRIVER` (or `--driver`) picks the agent CLI; everything else behaves
identically.

| Driver | Agent CLI | Review model | Coding model | Read-only reviewer via |
|--------|-----------|--------------|--------------|------------------------|
| `claude` (default) | Claude Code | `claude-opus-4-8` | `claude-sonnet-4-6` | `--permission-mode plan` |
| `pi` | pi | `deepseek/deepseek-v4-pro` | `deepseek/deepseek-v4-flash` | `--tools read,grep,find,ls` |

Override models with `HARNESS_MODEL` / `HARNESS_CODING_MODEL`. All settings:
[Configuration](docs/configuration.md).

## Security model

The harness exists to let an agent edit code and run commands unattended.
Treat it accordingly:

- **Specs, `verify:` gates and `.env` are trusted input.** Gate commands (from
  a spec's `verify:`, `--verify` / `HARNESS_VERIFY`, or the detected stack) run
  through the shell in the project directory with your user's permissions.
  Only run specs you wrote or reviewed. `.env` only supplies `HARNESS_*` keys,
  but those include the gate commands and binary paths.
- **The agents act unattended.** The `claude` driver's coder runs with
  `--permission-mode acceptEdits`; the `pi` driver runs `pi -p --approve`, i.e.
  tools are approved without prompting. Never set `HARNESS_PERMISSION_MODE` to
  `bypassPermissions` outside a sandbox.
- **Run it in isolation.** Prefer a container, VM or devcontainer with only the
  project mounted and least-privilege credentials.
- **Nothing is pushed.** Commits and feature-branch merges happen locally, into
  the branch you started from; `git push` and PRs are up to you.
- **Data that leaves the project dir:** local [telemetry](docs/telemetry.md)
  (full prompts and diffs, owner-only `0700` directory, never uploaded;
  `--no-telemetry` to disable) and, only if you configure it, the
  [Telegram mirror](docs/telegram.md).

Found a vulnerability? Please report it privately as described in
[SECURITY.md](SECURITY.md).

## Documentation

| Page | Contents |
|------|----------|
| [Writing specs](docs/writing-specs.md) | Spec template, frontmatter fields, id rules, discovery order |
| [Configuration](docs/configuration.md) | `.env` loading and precedence, drivers, every env var and CLI flag, verification gates per stack |
| [Architecture](docs/architecture.md) | Module map, feedback loop, structure and baseline gates, feature branches, idempotency, logs, project layout |
| [Telemetry](docs/telemetry.md) | What is recorded locally, where, and how to disable it |
| [Telegram mirror](docs/telegram.md) | Watching a run from your phone |
| [CHANGELOG](CHANGELOG.md) | Release history |

## Development

```bash
pip install -e '.[dev]'
pytest
```

The code lives in `harness_core/` (one responsibility per module, e.g.
`runner.py` for the loop, `driver.py` for the agent backends, `review.py` for
the reviewer); `harness.py` is a thin entry point and the `harness` console
script maps to `harness_core.cli:main`. The full annotated tree is in
[Architecture → Project layout](docs/architecture.md#project-layout).

## License

Released under the [MIT License](LICENSE).
