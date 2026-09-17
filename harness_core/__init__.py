"""Stack-agnostic agentic coding harness.

Drives Claude Code in headless mode over a list of specs, for a project
in any language/stack. The default model is Opus 4.8; the coding itself
is run with Sonnet 4.6. For each spec it:
  1. Skips the spec if it already passed and its spec content is unchanged
     (idempotent: the only thing that changes a run is the specs file).
  2. Prompts the coding model (`claude -p`) to implement the spec.
  3. Runs the verification gates -- per-spec `verify:`, else a global
     --verify/HARNESS_VERIFY override, else gates from the auto-detected
     stack profile (node / python / rust / go / ...).
  4. On failure, feeds the failing command + output back to the model and
     retries, up to --max-attempts times.
  5. On success, commits the change (one commit per verified spec).
  6. If a spec still fails after the last attempt, it HALTS the run so a
     human can inspect the logs in .harness/logs/<spec-id>/.

Stdlib only -- no pip install required.

`__version__` is the single source of truth for the version; the git release
tag (vX.Y.Z) must match it. Between releases `develop` carries a
`X.Y.Z.devN` pre-release marker so telemetry from unmerged work is
distinguishable from the last released version; the release skill replaces it
with the plain `X.Y.Z` it tags.

The implementation is split by responsibility:
  config       -- defaults, .env loading, resolved Settings
  frontmatter  -- minimal YAML-frontmatter parser
  specs        -- Spec model + spec loading
  state        -- resumable, idempotent run state
  environment  -- stack-profile detection + default gates
  commands     -- shell command execution with logging
  driver       -- the driver seam (backend selection, e.g. claude)
  agent        -- prompt building + headless agent invocation via the driver
  git          -- per-spec commits
  reporter     -- color-aware wrapper for all run/process output
  runner       -- the per-spec feedback loop
  telemetry    -- best-effort local diagnostic event sink
  cli          -- argument parsing + wiring (entrypoint: main)
"""

__version__ = "0.10.0.dev0"
