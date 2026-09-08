# Changelog

All notable changes to this project are documented here. The format is based
on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- S-013: Clear the pre-existing ruff failures so the lint gate starts green
- S-014: Make the git-committer agent commit instead of asking questions
- S-015: Never mark a spec passed when its work was not committed
- S-016: Abort a stalled spec instead of burning every remaining attempt
- S-017: Give every failing gate a share of the coder's failure-report budget
- S-018: Stop failing a spec for gates that were already red before it ran
- S-019: Record per-attempt timestamps and drop log paths that were never written
- S-020: Make the run-level telemetry bundle match its documented layout
- S-021: Record in run.json the gates each planned spec will actually run
- S-004: Add the telemetry sink module and a central cross-project data directory
- S-005: Parse driver usage data and emit an agent_call telemetry event per agent invocation
- S-006: Attribute telemetry to the running spec and emit gate_run and spec_outcome events
- S-007: Emit a verdict telemetry event per acceptance reviewer and structure review
- S-008: Capture a per-attempt diff of the project and record no-progress loop signals
- S-009: Finalise a self-contained per-spec telemetry bundle and append it to a root index
- S-010: Record each harness invocation in run.json and capture harness crashes with a traceback
- S-011: Document the telemetry feature in the README and .env.example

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
