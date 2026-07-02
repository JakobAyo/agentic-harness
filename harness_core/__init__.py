"""Stack-agnostic agentic coding harness.

Drives Claude Code in headless mode over a list of task specs, for a project
in any language/stack. The default model is Opus 4.8; the coding task itself
is run with Sonnet 4.6. For each task it:
  1. Skips the task if it already passed and its spec content is unchanged
     (idempotent: the only thing that changes a run is the specs file).
  2. Prompts the coding model (`claude -p`) to implement the task.
  3. Runs the verification gates -- per-task `verify:`, else a global
     --verify/HARNESS_VERIFY override, else gates from the auto-detected
     stack profile (node / python / rust / go / ...).
  4. On failure, feeds the failing command + output back to the model and
     retries, up to --max-attempts times.
  5. On success, commits the change (one commit per verified task).
  6. If a task still fails after the last attempt, it HALTS the run so a
     human can inspect the logs in .harness/logs/<task-id>/.

Stdlib only -- no pip install required.

`__version__` is the single source of truth for the version; the git release
tag (vX.Y.Z) must match it.

The implementation is split by responsibility:
  config       -- defaults, .env loading, resolved Settings
  frontmatter  -- minimal YAML-frontmatter parser
  tasks        -- Task model + spec loading
  state        -- resumable, idempotent run state
  environment  -- stack-profile detection + default gates
  commands     -- shell command execution with logging
  claude       -- prompt building + headless Claude Code invocation
  git          -- per-task commits
  reporter     -- color-aware wrapper for all run/process output
  runner       -- the per-task feedback loop
  cli          -- argument parsing + wiring (entrypoint: main)
"""

__version__ = "0.3.1"
