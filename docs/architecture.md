# Architecture

How the harness drives a spec from "pending" to "committed", what it writes to
disk, and how the code is laid out.

- [Module map](#module-map)
- [The feedback loop](#the-feedback-loop)
  - [Stall detection](#stall-detection)
  - [Structure gate](#structure-gate)
  - [Baseline gates](#baseline-gates)
- [One attempt, step by step](#one-attempt-step-by-step)
- [Feature branches](#feature-branches)
- [Terminal views](#terminal-views)
- [Idempotency and resuming](#idempotency-and-resuming)
- [Logs and state](#logs-and-state)
- [Project layout](#project-layout)

## Module map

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

    subgraph agents["Coding agent CLI (headless, via driver.py)"]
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
coder (`agent.py`, through the active backend in `driver.py`), the gates
(`commands.py`), the structure gate (`structure.py`), the reviewer
(`review.py`), the committer (`git.py`) and the feature-completion docs step
(`docs.py`), while `state.py` persists progress, `reporter.py` renders
everything you see in the terminal, and `telemetry.py` records the run locally
(see [Telemetry](telemetry.md)). The model names shown are the `claude`
driver's defaults; see [Choosing a driver](configuration.md#choosing-a-driver).

## The feedback loop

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

With `--review-panel N` (or a spec's `review_panel:` frontmatter) N independent
reviewers judge each attempt and the verdict is PASS only when every reviewer returns PASS.

### Stall detection

A spec also aborts early, before `--max-attempts` is reached, if the coder
visibly **stalls**: 3 consecutive attempts that each changed zero files and
repeated (near-)identically the previous attempt's failure report. This is
reported distinctly (`STALL`, not the generic "exhausted every attempt") so a
human scanning run output can tell a stuck coder — retrying the same failing
diff for no gain — from one that kept trying different things and simply ran
out of attempts.

### Structure gate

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
failure counts. It's on by default; disable it with `--no-baseline-gates` /
`HARNESS_BASELINE_GATES=0` to count every gate failure against the attempt.

## One attempt, step by step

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
- Branch names are validated with git's own ref-name rules before use, and a
  branch switch that fails **stops the run** rather than committing the
  feature's work onto the wrong branch.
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
branch.

## Terminal views

**`--list`** — every spec and its current state (`pending` / `passed` /
`failed` / `changed`), no model calls:

![harness --list](screenshots/01-list.png)

**`--dry-run`** — the resolved run header (project, models, detected stack,
state dir) plus exactly what would run and with which gates. Still no model
calls:

![harness --dry-run](screenshots/02-dry-run.png)

**A real run** — the per-spec loop in action: the coder finishes, each gate is
checked, the acceptance review runs, the change is committed, and a summary table
closes the run:

![a live harness run](screenshots/03-run.png)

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
  copied into the spec's [telemetry](telemetry.md) bundle.

A per-spec `attempts_log` summary is also kept in `state.json`.

The harness adds `.harness/` to the target project's `.git/info/exclude`, so
run state and logs are never swept into a commit (and nothing is added to the
project's tracked `.gitignore`). Bundled skills delivered into the project
(`.claude/skills/<name>/` or `.pi/skills/<name>/`) are excluded the same way.

## Project layout

```text
agentic-harness/
├── harness.py                          # entry point (python harness.py ...)
├── harness_core/                       # implementation, one responsibility per file
│   ├── __init__.py                     #   package + __version__
│   ├── cli.py                          #   argument parsing + wiring (`harness` console script)
│   ├── config.py                       #   defaults, .env loading, Settings
│   ├── frontmatter.py                  #   YAML-frontmatter parser
│   ├── specs.py                        #   Spec model + spec loading
│   ├── state.py                        #   resumable, idempotent run state
│   ├── environment.py                  #   stack-profile detection + default gates
│   ├── commands.py                     #   shell execution of gates with logging
│   ├── driver.py                       #   the driver seam: claude + pi backends
│   ├── agent.py                        #   prompt building + headless agent invocation
│   ├── review.py                       #   acceptance-criteria review agent + panel
│   ├── structure.py                    #   `## Files` structure gate
│   ├── git.py                          #   branches, merges, per-spec commits (git-committer agent)
│   ├── docs.py                         #   feature-completion CHANGELOG/README step
│   ├── skills.py                       #   delivers bundled skills to the active driver's dir
│   ├── agent_skills/
│   │   └── acceptance-review/SKILL.md  #   skill the acceptance reviewer runs with
│   ├── reporter.py                     #   color-aware wrapper for run output
│   ├── runner.py                       #   the per-spec feedback loop
│   ├── telemetry.py                    #   local, cross-project run telemetry
│   ├── telegram.py                     #   optional Telegram mirror of run output
│   └── _subprocess.py                  #   shared timeout-capped subprocess helper
├── .claude/skills/                     # Claude Code skills for working on/with the harness
│   ├── create-specs/                   #   author specs (+ scripts/check_specs_files.py)
│   ├── pr-description/                 #   draft PR text (+ scripts/collect_commits.py)
│   └── release/                        #   cut a release (+ scripts/prepare_release.py)
├── specs/
│   └── TEMPLATE.md                     # copy this to author new specs
├── tests/                              # pytest suite
│   ├── test_agent.py                   #   prompt building + agent invocation
│   ├── test_check_specs_files.py       #   create-specs `## Files` linter
│   ├── test_cli.py                     #   CLI run-crash telemetry wiring
│   ├── test_config.py                  #   env-var/driver default resolution
│   ├── test_docs.py                    #   feature-completion CHANGELOG/README step
│   ├── test_driver.py                  #   claude + pi command building/parsing
│   ├── test_environment.py             #   stack detection + gate resolution
│   ├── test_feature_branch_workflow.py #   end-to-end: branch/docs/merge-back run
│   ├── test_git.py                     #   commit message + Spec trailer
│   ├── test_reporter.py                #   review/structure rendering
│   ├── test_review.py                  #   acceptance reviewer + panel verdict
│   ├── test_runner.py                  #   the per-spec feedback loop
│   ├── test_specs.py                   #   spec loading + type/review mapping
│   ├── test_structure.py               #   structure gate
│   ├── test_telegram.py                #   Telegram mirror helpers
│   └── test_telemetry.py               #   telemetry location + bundles
├── conftest.py                         # pytest root: sys.path + per-test telemetry isolation
├── docs/                               # these docs + screenshots/
├── pyproject.toml                      # packaging (no runtime deps), `harness` script
├── .env.example                        # copy to .env to set defaults
├── CHANGELOG.md                        # release history
├── LICENSE                             # MIT
└── README.md
```
