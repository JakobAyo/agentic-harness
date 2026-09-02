"""Central, cross-project telemetry sink for diagnosing harness runs.

Every project the harness is run on shares one telemetry root outside any
project's git tree (`default_dir` / `HARNESS_TELEMETRY_DIR` / --telemetry-dir).
Inside that root, each project gets its own subdirectory keyed by a stable
`project_slug`, and each harness invocation gets a `run_id`. Later specs call
`emit()` at points in the coder/gate/review/outcome flow to append one JSON
object per line to that run's `events.jsonl` -- this module only builds the
sink: location resolution, the slug, the run id, and best-effort writing.

Telemetry is local-only and always on for now (no upload, no consent flag --
see the project decision this module implements). It must never break a run:
`begin_run`/`emit` swallow `OSError` and JSON-serialisation errors, print at
most one warning per run to stderr, and stay stdlib-only.

Module state (the active run, root, slug, spec context) is process-global,
guarded by a lock around each append -- not `contextvars`/`threading.local`,
since the review panel emits from a `ThreadPoolExecutor` and the harness only
ever processes one spec/attempt at a time, so a shared context is correct.
"""

from __future__ import annotations

import hashlib
import importlib
import inspect
import json
import os
import re
import secrets
import sys
import threading
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path

from . import __version__

_README_TEMPLATE = """\
# agentic-harness telemetry

This directory is the local, per-machine record of agentic-harness runs
across every project it has been run on. Nothing here is uploaded anywhere;
it exists so a human (or an AI) can inspect raw run data after the fact --
in particular to spot a spec stuck failing the same way attempt after
attempt with no progress.

## Layout

    <this dir>/
      README.md                      -- this file, regenerated on every run
      <project-slug>/
        <spec-id>/
          <run-id>/
            events.jsonl              -- one JSON object per line (see below)
            logs/                     -- per-attempt agent/gate transcripts
            attempt-N.diff            -- git diff produced by attempt N
            spec.md                   -- the spec text as run
            state-record.json         -- this spec's final state.json entry
        _runs/
          <run-id>/
            events.jsonl              -- events emitted outside any spec
                                         (preflight, run-level errors, ...)
            settings.json             -- resolved Settings for the run
            run.json                  -- run-level summary
            crash.json                -- present only if the run crashed
      index.jsonl                     -- one line per run, across all projects

`<project-slug>` is `<directory-name>-<8 hex chars of sha256(abs path)>`, so
two differently-located projects that happen to share a directory name never
collide. `<run-id>` is `<UTC timestamp>-<6 hex chars>`, one per harness
invocation.

## Event types

Each line in an `events.jsonl` is one JSON object with envelope keys
(`schema_version`, `event_type`, `timestamp`, `run_id`, `harness_version`,
`driver`, `project_slug`, `spec_id`, `spec_content_hash`, `attempt`, `stage`)
plus event-specific fields. Event types emitted by the harness:

  agent_call     -- one coder/review/commit agent invocation
  gate_run       -- one verification gate command
  verdict        -- an acceptance-review verdict
  attempt_end    -- one spec attempt finished (pass or fail)
  spec_outcome   -- a spec's final outcome for the run
  run_crash      -- the run stopped on an unhandled error
"""

_lock = threading.Lock()

_run_id: str | None = None
_root: Path | None = None
_slug: str | None = None
_driver_name: str | None = None
_spec_id: str | None = None
_spec_content_hash: str | None = None
_attempt: int | None = None
_warned = False


# --------------------------------------------------------------------------- #
# Location resolution
# --------------------------------------------------------------------------- #

def default_dir() -> Path:
    """Platform default telemetry root (no env var / CLI flag override)."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Local"
        return root / "agentic-harness" / "telemetry"
    if sys.platform == "darwin":
        return (Path.home() / "Library" / "Application Support"
                 / "agentic-harness" / "telemetry")
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base) if base else Path.home() / ".local" / "share"
    return root / "agentic-harness" / "telemetry"


def resolve_dir(flag: str | None = None) -> Path:
    """Telemetry root: `flag` (--telemetry-dir) > HARNESS_TELEMETRY_DIR > default.

    A relative value resolves against the current working directory.
    """
    val = flag if flag else os.environ.get("HARNESS_TELEMETRY_DIR")
    if val:
        return Path(val).resolve()
    return default_dir()


# --------------------------------------------------------------------------- #
# Project slug
# --------------------------------------------------------------------------- #

def _sanitize(name: str) -> str:
    return "".join(
        c if ("a" <= c <= "z" or "A" <= c <= "Z" or "0" <= c <= "9" or c in "._-")
        else "-"
        for c in name
    )


def project_slug(project_dir: Path) -> str:
    """`<sanitised dirname>-<8 hex chars of sha256(abs path)>`, stable per path."""
    abs_dir = Path(project_dir).resolve()
    digest = hashlib.sha256(str(abs_dir).encode("utf-8")).hexdigest()[:8]
    return f"{_sanitize(abs_dir.name)}-{digest}"


# --------------------------------------------------------------------------- #
# Run lifecycle
# --------------------------------------------------------------------------- #

def _generate_run_id() -> str:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{ts}-{secrets.token_hex(3)}"


def _warn_once(msg: str) -> None:
    global _warned
    if _warned:
        return
    _warned = True
    print(f"[telemetry] {msg} (continuing)", file=sys.stderr)


def begin_run(settings) -> str | None:
    """Start a telemetry run: resolve the root/slug, generate a run id, create
    `<root>/<slug>/_runs/<run_id>/`, and (re)write `<root>/README.md`.

    Best-effort: on failure this warns once and leaves telemetry inactive
    (`current_run_id()` stays `None`, `emit` stays a no-op) rather than
    raising.
    """
    global _run_id, _root, _slug, _driver_name
    root = settings.telemetry_dir if settings.telemetry_dir is not None else resolve_dir()
    slug = project_slug(settings.project_dir)
    run_id = _generate_run_id()
    try:
        (root / slug / "_runs" / run_id).mkdir(parents=True, exist_ok=True)
        (root / "README.md").write_text(_README_TEMPLATE, encoding="utf-8")
    except OSError as e:
        _warn_once(f"could not initialize telemetry directory {root}: {e}")
        return None

    with _lock:
        _root = root
        _slug = slug
        _run_id = run_id
        _driver_name = getattr(settings.driver, "name", None)
    return run_id


def current_run_id() -> str | None:
    return _run_id


def reset_for_tests() -> None:
    """Clear all module state. Called by the autouse test fixture."""
    global _run_id, _root, _slug, _driver_name
    global _spec_id, _spec_content_hash, _attempt, _warned
    with _lock:
        _run_id = None
        _root = None
        _slug = None
        _driver_name = None
        _spec_id = None
        _spec_content_hash = None
        _attempt = None
        _warned = False


# --------------------------------------------------------------------------- #
# Spec context
# --------------------------------------------------------------------------- #

def set_spec_context(spec_id: str, spec_content_hash: str) -> None:
    global _spec_id, _spec_content_hash, _attempt
    with _lock:
        _spec_id = spec_id
        _spec_content_hash = spec_content_hash
        _attempt = None


def set_attempt(attempt: int) -> None:
    global _attempt
    with _lock:
        _attempt = attempt


def clear_spec_context() -> None:
    global _spec_id, _spec_content_hash, _attempt
    with _lock:
        _spec_id = None
        _spec_content_hash = None
        _attempt = None


# --------------------------------------------------------------------------- #
# Prompt template hashing
# --------------------------------------------------------------------------- #

# stage -> (module, function) that builds that stage's prompt. Resolved
# lazily (inside prompt_template_hash) rather than imported at module load,
# since every one of these modules imports `telemetry` -- importing them
# here at the top would be a cycle.
_STAGE_BUILDERS = {
    "coder": ("harness_core.agent", "build_prompt"),
    "acceptance": ("harness_core.review", "build_review_prompt"),
    "structure": ("harness_core.structure", "build_structure_prompt"),
    "commit": ("harness_core.git", "git_commit"),
    "readme": ("harness_core.docs", "update_readme_best_effort"),
}


def prompt_template_hash(stage: str | None) -> str | None:
    """SHA-256 hex digest of the source code of the function that builds
    `stage`'s prompt -- stable across calls while that source is unchanged,
    `None` for an unknown or missing stage."""
    if stage is None:
        return None
    target = _STAGE_BUILDERS.get(stage)
    if target is None:
        return None
    module_name, func_name = target
    fn = getattr(importlib.import_module(module_name), func_name)
    return hashlib.sha256(inspect.getsource(fn).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# Failure-report normalisation & similarity (attempt_end no-progress signals)
# --------------------------------------------------------------------------- #

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_DIGITS_RE = re.compile(r"\d+")
_WHITESPACE_RE = re.compile(r"\s+")

_SIMILARITY_WINDOW = 20_000


def normalize_failure_report(report: str) -> str:
    """Normalise a failure report so two attempts differing only in
    timestamps, durations, line numbers, or colour codes compare equal: ANSI
    escapes stripped, lower-cased, every run of digits collapsed to a single
    `0`, and whitespace collapsed to single spaces.
    """
    text = _ANSI_RE.sub("", report)
    text = text.lower()
    text = _DIGITS_RE.sub("0", text)
    return _WHITESPACE_RE.sub(" ", text).strip()


def failure_signature(report: str | None) -> tuple[str | None, str | None]:
    """`(normalised_text, sha256_hex)` for a failure report, or `(None, None)`
    when there is no report (a passing attempt)."""
    if not report:
        return None, None
    normalized = normalize_failure_report(report)
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return normalized, digest


def similarity(previous: str | None, current: str | None) -> float | None:
    """Ratio in `[0.0, 1.0]` between two normalised failure reports, compared
    over at most their last `_SIMILARITY_WINDOW` characters each. `None` when
    either is missing (first attempt, or either attempt has no report).
    """
    if previous is None or current is None:
        return None
    return SequenceMatcher(
        None, previous[-_SIMILARITY_WINDOW:], current[-_SIMILARITY_WINDOW:],
    ).ratio()


# --------------------------------------------------------------------------- #
# Emitting
# --------------------------------------------------------------------------- #

def _timestamp() -> str:
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def emit(event_type: str, *, stage: str | None = None, **fields) -> None:
    """Append one JSON event to the active run's `events.jsonl`.

    A no-op (no files, no directories) before `begin_run` has been called.
    Routes to `<root>/<slug>/<spec_id>/<run_id>/events.jsonl` while a spec
    context is set, else to `<root>/<slug>/_runs/<run_id>/events.jsonl`.
    Never raises: an unwritable directory or a non-serialisable field prints
    at most one warning to stderr and the event is dropped.
    """
    with _lock:
        run_id = _run_id
        if run_id is None:
            return
        root, slug, driver_name = _root, _slug, _driver_name
        spec_id, spec_content_hash, attempt = _spec_id, _spec_content_hash, _attempt

        event = {
            "schema_version": 1,
            "event_type": event_type,
            "timestamp": _timestamp(),
            "run_id": run_id,
            "harness_version": __version__,
            "driver": driver_name,
            "project_slug": slug,
            "spec_id": spec_id,
            "spec_content_hash": spec_content_hash,
            "attempt": attempt,
            "stage": stage,
            **fields,
        }
        try:
            line = json.dumps(event)
        except (TypeError, ValueError) as e:
            _warn_once(f"could not serialize {event_type!r} event: {e}")
            return

        path = ((root / slug / spec_id / run_id / "events.jsonl") if spec_id is not None
                else (root / slug / "_runs" / run_id / "events.jsonl"))
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError as e:
            _warn_once(f"could not write event to {path}: {e}")
