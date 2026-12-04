# Changelog

All notable changes to this project are documented here. The format is based
on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.10.0] - 2026-12-04

### Added
- **Per-criterion review findings.** The acceptance reviewer now reports a
  `FINDING:` line for each acceptance criterion it judges, and every unmet
  criterion is kept in the feedback sent to the coder — grouped by
  criterion, deduplicated across reviewers and budget-capped — instead of
  being lost to a tail slice of long reviewer output.
- **Verdict telemetry** now records the unmet criterion IDs and the finding
  count for each review.
- The bundled `acceptance-review` skill was rewritten to require cited
  evidence (exact spec and output quotes) and bounded reading.
- A `dev-version` maintainer skill marks `develop` with an `X.Y.Z.devN`
  version so telemetry from unreleased work is distinguishable.
- **Telemetry opt-out**: `HARNESS_TELEMETRY=0` (or `false`/`off`/`no`) or
  `--no-telemetry` disables local telemetry entirely. The telemetry directory
  is now created owner-only (0700).
- **`--env-file PATH`** names the one `.env` file to load; the harness prints
  `harness: loaded settings from <path>` to stderr whenever it loads one.
- **GitHub Actions CI** (ruff + pytest on Python 3.9–3.14), Dependabot for
  actions, `SECURITY.md`, and package metadata (classifiers, keywords, URLs).
- Reference docs under `docs/` (configuration, architecture, telemetry,
  Telegram, writing specs); the README is now a short overview.

### Security
- **`.env` only supplies `HARNESS_*` keys (plus `TERMINAL`)**. Other keys,
  such as a project's own secrets, are no longer exported to the agent and
  gate processes.
- **The state dir (`.harness/`) is added to the target repo's
  `.git/info/exclude`**, and the commit step is told never to stage it, so
  run logs (full prompts and gate output) cannot end up in project history.
- **Spec ids must match `[A-Za-z0-9._-]+`** and may not be `.`/`..`, so an id
  can no longer write logs or telemetry outside the state dir.
- **Branch names from specs are validated** with `git check-ref-format`, and
  a failed branch checkout now halts the run instead of committing the spec
  onto the base branch.

### Changed
- Minimum Python is now **3.9** (it was documented as 3.8 but never worked
  there); the suite is verified on 3.9.
- **Every panel reviewer now runs on every attempt**, including the attempt
  that is about to be committed. The panel previously escalated: the
  correctness lens ran alone and the rest ran only after it returned FAIL. Any
  attempt the panel read was therefore an attempt already headed for a retry,
  while an attempt correctness passed was committed without the test-quality or
  scope lens ever reading it. Telemetry over 21 specs bears this out — 20 of
  them shipped on a single reviewer's verdict. Rejecting cheaply is safe, since
  a wrong rejection costs one retry; accepting cheaply is not, since a wrong
  acceptance is a commit. A `review_panel` of 3 now costs three reviewer calls
  per attempt rather than one on the accept path.
- **A review panel now has to be unanimous**, where it previously passed an
  attempt on a majority PASS. A majority vote is the right way to combine
  redundant estimates of one quantity, where disagreement is noise. These
  reviewers are not redundant: each answers a different question, so a scope
  reviewer reporting no scope creep is no evidence against a correctness
  reviewer reporting a broken requirement, and outvoting the dissenter discards
  a finding on the word of reviewers that never examined it. One panel member's
  FAIL now fails the attempt and its findings reach the coder. Ties, and
  therefore the advice to prefer an odd `review_panel`, no longer exist.

## [0.9.0] - 2026-09-08

### Added
- **Baseline gates** (`HARNESS_BASELINE_GATES` / `--no-baseline-gates`, on by
  default). Before a spec's very first attempt, on a clean git tree, the
  harness runs that spec's gates once unattended to measure which of them are
  already failing. From then on only a gate that was green at baseline and
  later fails counts against an attempt; one that was already red never does,
  though it still runs every attempt — so a coder that happens to fix it gets
  credit, and a real regression on top of it is still caught. This stops a
  spec burning every attempt on a broken lint invocation or a pre-existing
  test failure that has nothing to do with it. Pre-existing failures are
  printed when the baseline is taken, recorded in telemetry separately from an
  attempt's own gate runs, and listed separately in the coder's failure report
  marked as already broken and not its job to fix. The baseline is taken once
  per spec — never shared across specs, never re-measured between a spec's own
  attempts — and is skipped with a warning when the tree is dirty at spec
  start, in which case every gate failure counts as before.
- **Stall abort.** A spec now aborts early, before `--max-attempts` is
  reached, when the coder visibly stalls: three consecutive attempts that each
  changed zero files and repeated the previous attempt's failure report
  (near-)identically. It is reported distinctly as `STALL` rather than the
  generic "exhausted every attempt", so run output tells a stuck coder apart
  from one that kept trying different things and simply ran out of attempts.
- **A `run_start` event and `settings.json` at run level.** The run-level
  telemetry bundle now matches its documented layout: `begin_run` writes the
  settings snapshot as its own file alongside `run.json`, and emits a
  `run_start` event carrying the planned spec ids, redacted argv, cwd, and
  specs path.
- **`gates_by_spec` in the `run.json` settings snapshot** — each planned
  spec's `verify:` override, or the run-wide default gates when it has none,
  so a bundle records the gates each spec actually ran.

### Changed
- **The failure-report budget is now split per gate.** The coder's
  failure-history budget was previously spent by tailing the whole joined
  report, letting one huge gate's output starve a small gate out of view;
  each failing gate section now gets its own share.
- **The committer agent commits instead of asking.** Running unattended, it
  cannot wait for human feedback, so its prompt now instructs it to commit
  autonomously following project conventions and to explain any substitutions
  in its final message.

### Fixed
- **A spec is never marked passed when its work was not committed.** If the
  commit step leaves the working tree dirty — no commit made but changes
  present — the attempt now fails instead of passing silently, which
  previously let the next spec's coder run on top of uncommitted work or lost
  that work to a later `git clean`.
- **Per-attempt timestamps.** Attempt log entries all shared one run-start
  timestamp instead of each recording its own time.
- **Log paths that were never written** are no longer reported: the structure
  verdict event logged a `log_path` even when the deterministic clean pass
  wrote no log.
- Renamed ambiguous variable names in `test_reporter.py`, clearing the
  pre-existing ruff failures so the lint gate starts green.

## [0.8.0] - 2026-09-08

### Added
- **Telemetry**: the harness now keeps a local, per-machine record of its own
  runs so that bugs and performance problems in the harness itself can be
  diagnosed after the fact. It is local-only, always on for now, and never
  uploaded anywhere; a future version will add a single opt-in prompt before
  the code is shared more widely. `HARNESS_TELEMETRY_DIR` / `--telemetry-dir`
  points the sink at a central directory shared across every project the
  harness runs on, defaulting to the OS-appropriate per-machine data dir
  (`$XDG_DATA_HOME/agentic-harness/telemetry` on Linux, Application Support on
  macOS, `%LOCALAPPDATA%` on Windows). Every write is best-effort: a telemetry
  failure never breaks a run. See the new **Telemetry** section of the README
  for the full layout and event schema.
- **A diagnostic event stream per spec.** Each run writes an `events.jsonl`
  under `<project-slug>/<spec-id>/<run-id>/`, one JSON object per line with a
  common envelope (`schema_version`, `event_type`, `timestamp`, `run_id`,
  `harness_version`, `driver`, `project_slug`, `spec_id`, `spec_content_hash`,
  `attempt`, `stage`) plus event-specific fields:
  - `agent_call` — one coder/review/commit agent invocation, with the driver's
    own usage data (tokens, cost, duration, turns) parsed out of the JSON
    envelope, the call outcome, and a hash of the prompt template. Emitted on
    every `invoke_agent` path: headless, debug uncaptured, debug session, and
    exception.
  - `gate_run` — one verification gate command's result (exit code, duration,
    output size).
  - `verdict` — one acceptance-review panel member's or structure reviewer's
    PASS/FAIL verdict for an attempt.
  - `attempt_end` — one spec attempt finished, pass or fail.
  - `spec_outcome` — a spec's final outcome for the run (status, attempts used,
    commit).
  - `run_crash` — the run stopped on an unhandled error.
- **No-progress loop signals** on `attempt_end`, to spot a spec stuck failing
  the same way attempt after attempt: `identical_to_previous` (this attempt's
  normalised failure report hashes identically to the previous one's),
  `failure_similarity_to_previous` (a `0.0`–`1.0` similarity ratio), and
  `files_changed_by_coder` (files the coder step itself touched, measured
  around that step only, not the gates). The attempt loop also fingerprints
  the project tree before and after each coder step and writes a size-capped
  `attempt-N.diff`.
- **A self-contained per-spec bundle.** When a spec finishes, its bundle holds
  the full agent prompts and transcripts (coder, structure reviewer,
  acceptance reviewer(s), committer), the target project's per-attempt diffs,
  full gate output, the spec text as run, that spec's `state.json` entry, and
  the effective settings for it — enough to reconstruct the run without the
  original working tree. Each finalised bundle appends one line to
  `index.jsonl` at the telemetry root, which is the entry point for reading
  the whole store across projects.
- **A run-level record** in `_runs/<run-id>/`: `run.json` captures argv, cwd,
  planned spec ids, a settings snapshot, and the exit code, and `events.jsonl`
  there holds events emitted outside any spec (preflight, run-level errors).
  An unhandled error additionally writes `crash.json` with the traceback.
  Telegram credentials (`--telegram-token` / `--telegram-chat-id` and their
  values) are redacted from `run.json`'s `argv` and never written anywhere in
  telemetry.

## [0.7.0] - 2026-07-29

### Added
- A **debug mode** (`HARNESS_DEBUG` / `--debug`, with `TERMINAL` naming the
  emulator): instead of running an agent headless and captured, the harness
  seeds a real terminal session with the prompt so a developer can watch the
  agent work and type into it directly, and blocks on that session. It covers
  every agent step — coder, structure gate, acceptance reviewers, committer,
  and README updater — so a `--debug` run opens each one in the attached
  terminal rather than only the coding step.
- **Debug-session capture**, so a watched run still produces a real verdict.
  Debug mode previously judged a step by the terminal emulator's own exit code,
  which is `0` on several emulators regardless of the wrapped agent's real
  status, and left no output for reviewers' `VERDICT:` lines to be parsed from.
  The interactive command is now wrapped with util-linux `script` (when
  installed) to record the full session and the wrapped command's true exit
  status, both recovered after the terminal closes; the transcript is stripped
  of escape sequences and redraws and fed back through the same path as
  headless output. Falls back to the previous uncaptured, exit-code-only
  launch when no recorder is available.
- **Distinct reporting for a missing reviewer verdict.** The three-state
  `parse_verdict` result is threaded through `review_acceptance` and
  `review_structure`, so a reviewer that left no usable `VERDICT:` line —
  whether it errored or simply forgot to vote — is surfaced as "no verdict
  emitted" instead of being folded into a genuine FAIL.
- An **opt-in confirmation prompt** (`HARNESS_DEBUG_CONFIRM` /
  `--debug-confirm`) for a debug-mode reviewer step that emitted no usable
  verdict: the harness asks at its own terminal whether the step actually
  passed rather than silently treating it as not-met. It only fires with the
  flag on, debug mode enabled, and a real TTY on the harness's own stdin, so
  unattended runs never block, and an explicit PASS/FAIL from the reviewer is
  never second-guessed.
- Cross-linked `review_panel` sizing guidance across the README, `.env.example`,
  the create-specs skill, and `TEMPLATE.md`, including advice to prefer an odd
  panel size to avoid ties.

### Fixed
- `parse_verdict` now tolerates Markdown-decorated verdict lines. Reviewers
  sometimes wrap the `VERDICT:` line in bold, a heading, a blockquote, a list
  marker, or inline code, or add stray punctuation or emoji around the label or
  value; the decoration is scrubbed before matching so those lines still
  resolve. A line containing both PASS and FAIL tokens is treated as ambiguous
  and resets the verdict.

## [0.6.0] - 2026-07-07

### Added
- A **driver abstraction**: all agent-CLI-specific behaviour (executable,
  skills directory, default models, invocation command, result parsing) now
  sits behind a `Driver` interface in `harness_core/driver.py`, and every call
  site (runner, review, structure, docs, git) goes through `agent.invoke_agent`
  instead of building CLI commands or parsing their output directly.
  `harness_core/claude.py` was renamed to `agent.py` to reflect that it is now
  driver-agnostic. Claude Code (`claude`) remains the default
  (`HARNESS_DRIVER=claude`), so this is a non-breaking refactor that opens the
  seam for other backends.
- A **`pi` driver** with DeepSeek defaults, selectable via `HARNESS_DRIVER=pi`
  (or `--driver pi`), defaulting to `deepseek-v4-pro` (review) and
  `deepseek-v4-flash` (coding). pi has no interactive permission prompts — in
  print mode it runs its tools unattended — so "who may edit" is expressed as a
  `--tools` allowlist (`HARNESS_CODER_TOOLS` / `HARNESS_REVIEW_TOOLS`) rather
  than a permission mode. Skills are delivered to `.pi/skills`, mirroring the
  `.claude/skills` delivery for Claude Code.
- **Reviewer section scoping**: the acceptance and structure reviewers now each
  see only the spec `##` sections they actually judge (Goal / Acceptance
  Criteria / Out of Scope, and Goal / Files respectively) instead of the full
  spec body plus a caveat telling them to ignore the rest. It falls back to the
  full body when a required section heading isn't found, so a spec with
  unrecognised headings never silently loses a criterion.
- A **concurrent acceptance review panel**: when the acceptance review runs as
  a panel, its reviewers now run concurrently instead of one after another.
- A **per-spec `review_panel` override**: a spec's frontmatter can set
  `review_panel` to size its own acceptance panel, overriding the run-wide
  default.
- Documentation of the `review_panel` frontmatter key in the create-specs
  skill, with guidance on sizing the panel by spec complexity.
- A `-- READ` tag for `## Files` trees: an explicit marker for a file the spec
  reads or imports but does not change (produced by an earlier spec, or already
  in the repo). It replaces describing a context/reference file with a bare `#`
  comment, giving every meaningful file line a keyword the structure gate and
  the create-specs linter both parse. `-- READ` entries are context — known to
  the gate so touching them isn't flagged undeclared, but never enforced as a
  required change. Documented in the spec template and the create-specs skill.

### Changed
- The create-specs Files-section linter (`check_specs_files.py`) is now strict
  about tags: every **file** entry must carry exactly one tag (`-- ADD` /
  `-- MODIFY` / `-- DELETE` / `-- RENAME`, or `-- READ` for a file only
  read/imported). A file described with a bare `#` comment and no tag, or an
  unrecognised `-- WORD`, is now a hard error — only directory/parent nodes may
  be untagged. This stops reference files sneaking in without a keyword, which
  left the coder and the structure gate unable to tell a file to change from one
  merely read.

### Fixed
- The structure gate's `## Files` parser folded a context line's trailing `#`
  comment (and any `-- READ`/stray annotation) into the reconstructed file path,
  corrupting `all_paths` — so a legitimately-changed context file could read as
  an undeclared surprise and the reviewer saw garbage paths. The path is now
  taken as the text before the first annotation, and full-line comments inside
  the tree fence are skipped, matching the create-specs linter.
- The commit step no longer delegates to a separate `@git-committer` agent; the
  active driver writes the commit directly (still appending the `Spec:` trailer),
  which keeps committing consistent across drivers.

## [0.5.0] - 2026-07-06

### Added
- A **structure gate**: after the command gates pass, the harness now enforces
  the spec's `## Files` plan (previously advisory) instead of merely suggesting
  it. It is a mix of a computational check and a review agent — a deterministic
  diff compares the plan's `ADD`/`MODIFY`/`DELETE`/`RENAME` tags against the
  coder's actual (uncommitted) changeset, and only when they disagree does an
  independent read-only agent decide whether the coder genuinely followed the
  plan (edited the tagged files in place, no duplicate, no silent
  restructuring). It sits *before* the acceptance review in the escalation
  ladder (gates → structure → acceptance) and its FAIL feeds back to the coder
  like any other failure. On by default; disable with `--no-structure-gate` /
  `HARNESS_STRUCTURE_GATE=0`. Specs with no `## Files` section, and `chore`
  specs, are unaffected.
- A `## Files` section in the spec template: a partial, annotated project tree
  where changed entries are tagged inline (`-- ADD` / `-- MODIFY` / `-- DELETE`
  / `-- RENAME`) and surrounding entries stay as context. It shows the coder
  the right existing file to edit in place rather than duplicating it, and is
  what the new structure gate checks the changeset against.

### Changed
- The acceptance review now reports a **per-lens breakdown** when it runs as a
  panel: instead of a single met/NOT-met line, each reviewer's lens
  (`correctness`, `test quality`, `scope`) prints its own ✓/✗, the summary line
  gains an `N/M passed` tally, and every failing lens points at its own
  reviewer log. A lone (non-panel) reviewer is unchanged. This also fixes the
  panel failure line, which previously linked to a base log that is never
  written when a panel runs.
- Renamed the **"task" vocabulary to "spec"** throughout, since these Markdown
  files are specifications: the id scheme is now `S-NNN` (was `T-NNN`), specs
  live in `./specs` (`HARNESS_SPECS` default), the template is
  `specs/TEMPLATE.md`, the authoring skill is now `/create-specs`, and the
  internal `Task`/`load_tasks` symbols became `Spec`/`load_specs`. The
  state-file key changed from `task` to `spec`, so an existing
  `.harness/state.json` resets — every spec shows `pending` on the next run.

## [0.4.1] - 2026-07-06

### Changed
- Feature branches now **stack**: when every task in a `branch:` group passes,
  the harness merges that branch back into the run's base branch with a
  `--no-ff` merge commit instead of pushing it and opening a pull request. Each
  later feature is forked from the base branch, so landing one there means the
  next builds on top of it — the fix for task chains where task N+1 depends on
  task N's code. The `--no-ff` keeps every feature visible as its own branch in
  the history graph. Merges stay local (no push, no PR); a failed merge now
  halts the run rather than warning and continuing, since later features fork
  from an unmerged base.

### Removed
- The pull-request automation (`harness_core/pr.py`, the `gh` preflight check,
  and the `push_branch` git helper). Opening PRs is no longer part of the
  feature-branch workflow.

## [0.4.0] - 2026-07-04

### Added
- Optional per-task `branch` field: consecutive tasks sharing a `branch:`
  value are grouped into one feature. The harness checks it out from the
  run's starting branch (never from a previously finished feature's branch),
  runs its tasks one at a time through the normal loop, then -- once every
  task in the group passes -- appends a CHANGELOG `Unreleased` entry, makes
  one best-effort agent attempt to update README.md, commits, pushes the
  branch to `origin`, and opens a pull request against the branch it forked
  from via the `gh` CLI. The harness never merges, approves, or closes the
  PR, so a human always reviews it; a push or PR-creation failure warns with
  the manual commands instead of halting the run.
- End-to-end regression test (`tests/test_feature_branch_workflow.py`)
  driving a run over a synthetic two-feature task batch against a real
  temporary git repo, proving the branch/document/push/PR pipeline holds
  together across more than one feature in a single run.

### Changed
- README documents the new `branch` task field and the feature-branch
  workflow it triggers.

## [0.3.1] - 2026-07-02

### Changed
- README documents the per-task `type` field (`chore` skips the acceptance
  reviewer), the `Spec: <id>` commit trailer, and adds the new test files and
  bundled skills to the project layout.

## [0.3.0] - 2026-07-02

### Added
- Spec-driven commits: `git_commit()` and the `@git-committer` prompt now append
  a `Spec: <id>` trailer, linking each commit to its driving task.
- Optional per-task `type` field (`feat|fix|chore|debug`) in task frontmatter;
  `chore` tasks skip the acceptance reviewer (gates-only), others run it. The
  global review switch remains the master control.

### Changed
- Spec template and acceptance-review guidelines now separate functional
  requirements (Goal, Acceptance Criteria — judged by the reviewer) from
  technical/advisory Implementation Notes (guide the implementer, not extra
  requirements).

## [0.2.1] - 2026-07-02

### Added
- Prompt-composition logging so the coder prompt's context sources are visible.
- Bundled `acceptance-review` skill, synced into managed projects.
- `release` skill for cutting versioned releases.

### Changed
- Dropped the redundant project-convention injection from the coder prompt.

## [0.2.0] - 2026-07-02

### Added
- Multi-reviewer acceptance panel (`--review-panel` / `HARNESS_REVIEW_PANEL`);
  each reviewer uses a distinct lens and the verdict is PASS only on a majority.
- Read-only permission mode for the acceptance reviewer
  (`--review-permission-mode` / `HARNESS_REVIEW_PERMISSION_MODE`, default `plan`).
- Coverage-threshold backstop gate (`--min-coverage` / `HARNESS_MIN_COVERAGE`)
  for the node/python profiles.
- Type-check and structural-fitness gates, added to the node/python profiles
  only when the project is already configured for them (typecheck script /
  mypy / pyright; dependency-cruiser / import-linter).
- Injection of the target project's own `CLAUDE.md` / `CONVENTIONS.md` into the
  coder prompt.

### Changed
- Retries now feed back the full history of failed attempts (older ones
  condensed, the most recent in full) instead of only the previous one.
- Gates now all run and every failure is aggregated per attempt, instead of
  stopping at the first failing gate.

## [0.1.4] - 2026-06-24

First public release.

### Added
- MIT `LICENSE` — the harness is now open source.
- `__version__` in `harness_core` and a `--version` CLI flag.
- `CHANGELOG.md`.

## [0.1.3] - 2026-06-24

### Added
- Optional Telegram mirror for unattended runs.
- Hard timeouts (`--agent-timeout`, `--gate-timeout`) and an `--allow-dirty`
  guard that refuses to run against a dirty git tree by default.

### Changed
- Rewrote the README with architecture diagrams and screenshots.

### Fixed
- Reviewer intro sentence and stronger anti-gaming rules (reject tautological
  tests, deleted tests, loosened configs).
- Report a commit SHA only when `HEAD` actually advances.

## [0.1.1] - 2026-06-18

### Added
- Stack-agnostic operation via multi-language stack profiles
  (node / python / rust / go / ...).
- Independent acceptance-criteria review agent (Opus 4.8).
- Per-task git commits with captured `git-committer` output.

[0.10.0]: https://github.com/JakobAyo/agentic-harness/releases/tag/v0.10.0
[0.9.0]: https://github.com/JakobAyo/agentic-harness/releases/tag/v0.9.0
[0.8.0]: https://github.com/JakobAyo/agentic-harness/releases/tag/v0.8.0
[0.7.0]: https://github.com/JakobAyo/agentic-harness/releases/tag/v0.7.0
[0.6.0]: https://github.com/JakobAyo/agentic-harness/releases/tag/v0.6.0
[0.5.0]: https://github.com/JakobAyo/agentic-harness/releases/tag/v0.5.0
[0.4.1]: https://github.com/JakobAyo/agentic-harness/releases/tag/v0.4.1
[0.4.0]: https://github.com/JakobAyo/agentic-harness/releases/tag/v0.4.0
[0.3.1]: https://github.com/JakobAyo/agentic-harness/releases/tag/v0.3.1
[0.3.0]: https://github.com/JakobAyo/agentic-harness/releases/tag/v0.3.0
[0.2.1]: https://github.com/JakobAyo/agentic-harness/releases/tag/v0.2.1
[0.2.0]: https://github.com/JakobAyo/agentic-harness/releases/tag/v0.2.0
[0.1.4]: https://github.com/JakobAyo/agentic-harness/releases/tag/v0.1.4
[0.1.3]: https://github.com/JakobAyo/agentic-harness/releases/tag/v0.1.3
[0.1.1]: https://github.com/JakobAyo/agentic-harness/releases/tag/v0.1.1
