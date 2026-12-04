# Telemetry

The harness keeps a local, per-machine record of its own runs, separate from
the target project's git tree, so bugs and performance problems in the harness
itself can be diagnosed after the fact. Telemetry is **local-only and never
uploaded anywhere** — it exists purely for the harness's own diagnostics.

It is **on by default**. Disable it for one run with `--no-telemetry`, or
everywhere with `HARNESS_TELEMETRY=0` (in the environment or `.env`).

- [Where it lands](#where-it-lands)
- [Layout](#layout)
- [Event types](#event-types)
- [What's in a bundle](#whats-in-a-bundle)
- [Feeding it to an AI](#feeding-it-to-an-ai)

## Where it lands

Default root, resolved once at run start:

| Platform | Default location |
|----------|-------------------|
| Linux / other | `$XDG_DATA_HOME/agentic-harness/telemetry`, or `~/.local/share/agentic-harness/telemetry` when `XDG_DATA_HOME` is unset. |
| macOS | `~/Library/Application Support/agentic-harness/telemetry` |
| Windows | `%LOCALAPPDATA%\agentic-harness\telemetry`, or `~\AppData\Local\agentic-harness\telemetry` when `LOCALAPPDATA` is unset. |

Override with `HARNESS_TELEMETRY_DIR` or `--telemetry-dir` (flag wins over env
var); a relative value resolves against the current working directory. This
one root is shared across every project the harness is run on. The directory
is created with `0700` permissions (owner-only), because bundles contain full
prompts, transcripts and diffs of your code.

## Layout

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

## Event types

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

## What's in a bundle

A spec's bundle (`<slug>/<spec-id>/<run-id>/`) is self-contained and contains
the **full** agent prompts and transcripts (coder, structure reviewer,
acceptance reviewer(s), committer), the target project's per-attempt diffs
(i.e. its source code changes), and full gate command output. Telegram
credentials (`--telegram-token`/`--telegram-chat-id` and their values) are
never written anywhere in telemetry — `run.json`'s `argv` has them redacted.

If you work on code you may not keep copies of outside the project, turn
telemetry off (`HARNESS_TELEMETRY=0`) or point `HARNESS_TELEMETRY_DIR` at an
appropriate location.

## Feeding it to an AI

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
