# Configuration

Every setting has a built-in default, can be set in `.env` or the environment,
and can be overridden per run with a CLI flag.

- [`.env` and precedence](#env-and-precedence)
- [Choosing a driver](#choosing-a-driver)
- [Environment variables](#environment-variables)
- [Command-line flags](#command-line-flags)
- [Verification gates](#verification-gates)

## `.env` and precedence

Defaults can be set in a `.env` file so you don't repeat flags. Copy the
template and edit it:

```bash
cp .env.example .env
```

By default `.env` is loaded from the current working directory first, then
from the harness repo root. Pass `--env-file PATH` to name the file
explicitly instead. Whenever a file is loaded, the harness says so on stderr:

```text
harness: loaded settings from /path/to/.env
```

Only keys that start with `HARNESS_` are loaded from `.env`; every other key
in the file is ignored, so a `.env` can't silently change `PATH`, API keys or
anything else in the process environment the agents and gates inherit. The
loader never overwrites a variable already set in the real environment.
Precedence, highest first:

**explicit CLI flag → real (exported) environment variable → `.env` → built-in default**

`.env` is gitignored; `.env.example` is committed. Treat `.env` as trusted
input — see [Security model](../README.md#security-model).

## Choosing a driver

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
defaults, not a stale Claude model).

The `pi` driver has no interactive permission prompts — it is invoked as
`pi -p … --approve`, so it runs its tools unattended — and where the `claude`
driver expresses "who may edit" via `--permission-mode` /
`--review-permission-mode`, `pi` uses a `--tools` allowlist via
`HARNESS_CODER_TOOLS` (coder, empty = pi's built-in tools) and
`HARNESS_REVIEW_TOOLS` (reviewer, default `read,grep,find,ls`, must stay
read-only). Each driver's binary is independently configurable
(`HARNESS_CLAUDE_BIN` / `HARNESS_PI_BIN`) so you can preconfigure both and
switch drivers with just `HARNESS_DRIVER`.

## Environment variables

Every value below is a *default* that a CLI flag can still override.

| Variable | CLI flag | Default | Purpose |
|----------|----------|---------|---------|
| `HARNESS_SPECS` | `--specs` | (required) | Spec `.md` file or directory of them. |
| `HARNESS_PROJECT_DIR` | `--project-dir` | `.` | Root of the project the agent edits (any stack). |
| `HARNESS_STATE_DIR` | `--state-dir` | `<project-dir>/.harness` | Where `state.json` + logs are written. |
| `HARNESS_TELEMETRY` | `--no-telemetry` | `1` (on) | Record local run telemetry. Set `0` to disable it. See [Telemetry](telemetry.md). |
| `HARNESS_TELEMETRY_DIR` | `--telemetry-dir` | OS-appropriate per-machine data dir | Central directory for local diagnostic run data, shared across projects. See [Telemetry](telemetry.md). |
| `HARNESS_DRIVER` | `--driver` | `claude` | Backend that invokes the coding agent: `claude` or `pi`. See [Choosing a driver](#choosing-a-driver). |
| `HARNESS_MODEL` | `--model` | active driver's default | Model for the acceptance-criteria **review** agent. |
| `HARNESS_CODING_MODEL` | `--coding-model` | active driver's default | Model used for the **coding** itself. |
| `HARNESS_REVIEW` | `--no-review` | `1` (on) | Run the review agent after gates pass. Set `0` to skip it. |
| `HARNESS_REVIEW_PANEL` | `--review-panel` | `1` | Number of independent reviewers per attempt; verdict is PASS only on a majority PASS. `1` matches the single-reviewer behaviour. A spec's frontmatter `review_panel` overrides this (and the CLI flag) for that spec only — size it to the spec's complexity/risk, and prefer an odd number to avoid ties. |
| `HARNESS_STRUCTURE_GATE` | `--no-structure-gate` | `1` (on) | Enforce the spec's `## Files` plan after gates pass (diff + agent adjudication). Set `0` to skip. No-op for specs without a `## Files` section. |
| `HARNESS_BASELINE_GATES` | `--no-baseline-gates` | `1` (on) | Before a spec's first attempt, on a clean tree, run its gates once to measure pre-existing failures so they never count against this spec. See [Baseline gates](architecture.md#baseline-gates). Set `0` to count every gate failure. |
| `HARNESS_MAX_ATTEMPTS` | `--max-attempts` | `5` | Retries per spec before the run halts. |
| `HARNESS_MAX_FAILURE_CHARS` | `--max-failure-chars` | `8000` | Chars of failing output fed back to the model on retry. |
| `HARNESS_AGENT_TIMEOUT` | `--agent-timeout` | `1800` | Hard cap (seconds) per agent call; a wedged agent is killed. |
| `HARNESS_GATE_TIMEOUT` | `--gate-timeout` | `900` | Hard cap (seconds) per verification gate; a hung gate is killed. |
| `HARNESS_DEBUG` | `--debug` | `0` (off) | Run every agent step — coder, acceptance reviewer(s), structure reviewer — in a new interactive terminal seeded with the same prompt, instead of headless/captured. The session is recorded to a transcript alongside the step's log; the harness blocks until the session exits, then recovers the agent's real exit status from inside the terminal and reads the transcript back exactly as it would headless output, so a reviewer's `VERDICT:` line is honoured. Falls back to an uncaptured launch (coarser exit-code-only signal) if no session recorder (`script`, from util-linux) is installed. |
| `TERMINAL` (no `HARNESS_` prefix) | (none) | `x-terminal-emulator` | Terminal emulator debug mode launches, invoked as `$TERMINAL -e <cmd>` (xterm, urxvt, alacritty, kitty, konsole, ...). Read from the real environment (it is not a `HARNESS_` key, so `.env` can't set it). |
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
| `HARNESS_TELEGRAM` | `--telegram` / `--no-telegram` | `1` (on) | Mirror run output to a Telegram chat (only when a token **and** chat id are also set). See [Telegram mirror](telegram.md). |
| `HARNESS_TELEGRAM_TOKEN` | `--telegram-token` | (none) | Telegram bot token from @BotFather. |
| `HARNESS_TELEGRAM_CHAT_ID` | `--telegram-chat-id` | (none) | Telegram chat id to send the mirror to. |

## Command-line flags

CLI flags override env vars and `.env`. `--list` / `--dry-run` /
`--allow-dirty` / `--env-file` are flag-only (no env var).

| Flag | Default | Purpose |
|------|---------|---------|
| `--specs` | (required) | Spec file or directory of spec files. |
| `--project-dir` | `.` | Root of the project the agent edits (any stack). |
| `--state-dir` | `<project-dir>/.harness` | Where state + logs are written. |
| `--env-file PATH` | (cwd `.env`, then repo-root `.env`) | Load `HARNESS_*` settings from this file instead of searching for `.env`. |
| `--no-telemetry` | (telemetry on) | Don't record local telemetry for this run (`HARNESS_TELEMETRY=0`). See [Telemetry](telemetry.md). |
| `--telemetry-dir` | OS-appropriate per-machine data dir | Central directory for local diagnostic run data, shared across projects (`HARNESS_TELEMETRY_DIR`). See [Telemetry](telemetry.md). |
| `--driver` | `claude` | Backend that invokes the coding agent: `claude` or `pi`. |
| `--model` | active driver's default | Model for the acceptance-criteria review agent. |
| `--coding-model` | active driver's default | Model used for the coding itself. |
| `--no-review` | (review on) | Disable the review agent; pass on gates alone. |
| `--review-panel` | `1` | Independent reviewers per attempt; PASS only on a majority PASS. `1` = single reviewer. A spec's frontmatter `review_panel` overrides this for that spec only — prefer an odd number to avoid ties. |
| `--no-structure-gate` | (gate on) | Disable the `## Files` structure gate. No-op for specs without a `## Files` section. |
| `--no-baseline-gates` | (baseline on) | Disable the pre-attempt baseline gate run (`HARNESS_BASELINE_GATES=0`). See [Baseline gates](architecture.md#baseline-gates). |
| `--max-attempts` | `5` | Retries per spec before halting. |
| `--max-failure-chars` | `8000` | Chars of failing output fed back to the model on retry. |
| `--agent-timeout` | `1800` | Hard cap (seconds) per agent call. |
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

Gates are the commands that prove a spec is done — every one must exit `0`.
They run through the shell (`shell=True`) in the project directory, so treat
them as trusted input. They are resolved with this precedence (highest first):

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
