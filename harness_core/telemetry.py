"""Central, cross-project telemetry sink for diagnosing harness runs.

Every project the harness is run on shares one telemetry root outside any
project's git tree (`default_dir` / `HARNESS_TELEMETRY_DIR` / --telemetry-dir).
Inside that root, each project gets its own subdirectory keyed by a stable
`project_slug`, and each harness invocation gets a `run_id`. Later specs call
`emit()` at points in the coder/gate/review/outcome flow to append one JSON
object per line to that run's `events.jsonl` -- this module only builds the
sink: location resolution, the slug, the run id, and best-effort writing.

Telemetry is local-only (no upload) and on by default. `HARNESS_TELEMETRY=0`
(or false/off/no) or `--no-telemetry` turns it off completely: `begin_run`
then creates no directory and every later writer stays a no-op. The root is
created with mode 0o700 since bundles hold full prompts and gate output.
It must never break a run:
`begin_run`/`emit` swallow `OSError` and JSON-serialisation errors, print at
most one warning per run to stderr, and stay stdlib-only.

Module state (the active run, root, slug, spec context) is process-global,
guarded by a lock around each append -- not `contextvars`/`threading.local`,
since the review panel emits from a `ThreadPoolExecutor` and the harness only
ever processes one spec/attempt at a time, so a shared context is correct.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import inspect
import json
import os
import platform
import re
import secrets
import shutil
import sys
import threading
import time
import traceback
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
attempt with no progress. Disable it with HARNESS_TELEMETRY=0 or
--no-telemetry.

## Layout

    <this dir>/
      README.md                      -- this file, regenerated on every run
      <project-slug>/
        <spec-id>/
          <run-id>/
            events.jsonl              -- one JSON object per line (see below)
            logs/                     -- copy of .harness/logs/<spec-id>/<run>/:
                                         coder/verify/structure/review/commit
                                         logs, .session.log transcripts,
                                         attempt-N.diff
            spec.md                   -- the spec text as run
            state-record.json         -- this spec's state.json entry
            settings.json             -- effective settings for this spec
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

  run_start      -- a run began: run id, planned spec ids, run metadata
  agent_call     -- one coder/review/commit agent invocation
  gate_run       -- one verification gate command
  verdict        -- an acceptance-review verdict
  attempt_end    -- one spec attempt finished (pass or fail)
  spec_outcome   -- a spec's final outcome for the run
  run_crash      -- the run stopped on an unhandled error
"""

# --telegram-token/--telegram-chat-id and their values must never reach
# run.json/crash.json -- these are the only two secret-bearing CLI flags.
_REDACTED_FLAGS = ("--telegram-token", "--telegram-chat-id")

_lock = threading.Lock()

_run_id: str | None = None
_root: Path | None = None
_slug: str | None = None
_driver_name: str | None = None
_spec_id: str | None = None
_spec_content_hash: str | None = None
_attempt: int | None = None
_last_stage: str | None = None
_run_json_path: Path | None = None
_run_start_monotonic: float | None = None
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


_OFF_VALUES = ("0", "false", "off", "no")


def disabled_by_env() -> bool:
    """True when `HARNESS_TELEMETRY` is set to 0/false/off/no (any case)."""
    val = os.environ.get("HARNESS_TELEMETRY")
    return val is not None and val.strip().lower() in _OFF_VALUES


def is_enabled(settings) -> bool:
    """Telemetry runs unless the settings (`--no-telemetry` /
    `HARNESS_TELEMETRY`) or the live environment switch it off."""
    return getattr(settings, "telemetry_enabled", True) and not disabled_by_env()


def _ensure_root(root: Path) -> None:
    """Create the telemetry root owner-only (0o700). A root the harness
    creates, or the platform default root, is (re)tightened to 0o700; a
    pre-existing user-chosen directory keeps its permissions."""
    existed = root.is_dir()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not existed or root == default_dir():
        os.chmod(root, 0o700)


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


def redact_argv(argv: list[str]) -> list[str]:
    """`argv` with the value following `--telegram-token`/`--telegram-chat-id`
    (either spelling, `--flag value` or `--flag=value`) replaced by
    `"<redacted>"`, so a token/chat id never lands in `run.json`."""
    result: list[str] = []
    skip_next = False
    for arg in argv:
        if skip_next:
            result.append("<redacted>")
            skip_next = False
            continue
        matched = False
        for flag in _REDACTED_FLAGS:
            if arg == flag:
                result.append(arg)
                skip_next = True
                matched = True
                break
            if arg.startswith(flag + "="):
                result.append(f"{flag}=<redacted>")
                matched = True
                break
        if not matched:
            result.append(arg)
    return result


def begin_run(settings, specs: list | None = None, *, gates: list[str] | None = None,
              stack: str | None = None, argv: list[str] | None = None) -> str | None:
    """Start a telemetry run: resolve the root/slug, generate a run id, create
    `<root>/<slug>/_runs/<run_id>/`, (re)write `<root>/README.md`, and write
    `run.json` describing how the run was started.

    `specs` (the run's planned specs, in order) and `gates`/`stack` (the
    run-wide resolved gates and stack, as `cli.main` already computes them)
    feed `run.json`'s `planned_spec_ids` and `settings` snapshot; `argv`
    defaults to `sys.argv`. The snapshot's `gates` stays the run-wide
    default, and `gates_by_spec` records what each planned spec will
    actually run: its own `verify:` override, or `gates` otherwise.

    Best-effort: on failure this warns once and leaves telemetry inactive
    (`current_run_id()` stays `None`, `emit` stays a no-op) rather than
    raising. When telemetry is disabled (`is_enabled`) it returns `None`
    without touching the filesystem.
    """
    global _run_id, _root, _slug, _driver_name
    global _last_stage, _run_json_path, _run_start_monotonic
    if not is_enabled(settings):
        return None
    root = settings.telemetry_dir if settings.telemetry_dir is not None else resolve_dir()
    slug = project_slug(settings.project_dir)
    run_id = _generate_run_id()
    run_dir = root / slug / "_runs" / run_id
    try:
        _ensure_root(root)
        run_dir.mkdir(parents=True, exist_ok=True)
        (root / "README.md").write_text(_README_TEMPLATE, encoding="utf-8")
    except OSError as e:
        _warn_once(f"could not initialize telemetry directory {root}: {e}")
        return None

    with _lock:
        _root = root
        _slug = slug
        _run_id = run_id
        _driver_name = getattr(settings.driver, "name", None)
        _last_stage = None

    start_monotonic = time.monotonic()
    default_gates = gates if gates is not None else []
    snapshot = settings_snapshot(
        settings, gates=default_gates,
        stack=(stack if stack is not None else "auto"),
        review_panel=settings.review_panel,
    )
    snapshot["gates_by_spec"] = {
        s.id: (s.verify if s.verify is not None else list(default_gates))
        for s in (specs or [])
    }
    planned_spec_ids = [s.id for s in specs] if specs is not None else []
    resolved_argv = redact_argv(argv if argv is not None else sys.argv)
    cwd = os.getcwd()
    run_json_path = run_dir / "run.json"
    data = {
        "run_id": run_id,
        "started_at": _timestamp(),
        "argv": resolved_argv,
        "cwd": cwd,
        "specs_path": str(settings.specs),
        "planned_spec_ids": planned_spec_ids,
        "settings": snapshot,
        "ended_at": None,
        "exit_code": None,
        "duration_s": None,
    }
    try:
        run_json_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError as e:
        _warn_once(f"could not write run.json: {e}")
        run_json_path = None

    try:
        (run_dir / "settings.json").write_text(
            json.dumps(snapshot, indent=2), encoding="utf-8")
    except OSError as e:
        _warn_once(f"could not write settings.json: {e}")

    with _lock:
        _run_json_path = run_json_path
        _run_start_monotonic = start_monotonic

    emit("run_start", planned_spec_ids=planned_spec_ids, argv=resolved_argv,
         cwd=cwd, specs_path=str(settings.specs))
    return run_id


def _finalize_run_json(exit_code: int | None) -> None:
    """Best-effort rewrite of `run.json` with `ended_at`/`exit_code`/
    `duration_s` filled in. A no-op if `run.json` was never written."""
    with _lock:
        path = _run_json_path
        start = _run_start_monotonic
    if path is None:
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data["ended_at"] = _timestamp()
        data["exit_code"] = exit_code
        data["duration_s"] = time.monotonic() - start if start is not None else None
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except (OSError, ValueError) as e:
        _warn_once(f"could not finalize run.json: {e}")


def end_run(exit_code: int | None) -> None:
    """Rewrite `run.json` with the run's outcome. Called with the exit code
    the harness is about to return to the shell; never called for `--list`/
    `--dry-run`, which write no `run.json` at all."""
    _finalize_run_json(exit_code)


def _record_crash(exc: BaseException) -> None:
    """Best-effort `crash.json` + `run_crash` event for an exception that is
    about to escape the run. Never raises -- a failure here must never mask
    the original exception, which the caller re-raises regardless."""
    with _lock:
        run_id, root, slug = _run_id, _root, _slug
        spec_id, attempt, last_stage = _spec_id, _attempt, _last_stage
    if run_id is None:
        return

    interrupted = isinstance(exc, KeyboardInterrupt)
    exception_type = type(exc).__name__
    message = str(exc)
    try:
        crash = {
            "timestamp": _timestamp(),
            "exception_type": exception_type,
            "message": message,
            "traceback": traceback.format_exc(),
            "interrupted": interrupted,
            "spec_id": spec_id,
            "attempt": attempt,
            "last_stage": last_stage,
        }
        path = root / slug / "_runs" / run_id / "crash.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(crash, indent=2), encoding="utf-8")
    except Exception as e:
        _warn_once(f"could not write crash report: {e}")

    try:
        emit("run_crash", exception_type=exception_type, message=message,
             interrupted=interrupted, spec_id=spec_id, attempt=attempt,
             last_stage=last_stage)
    except Exception:
        pass

    try:
        _finalize_run_json(None)
    except Exception:
        pass


@contextlib.contextmanager
def run_guard():
    """Wrap the run's main body: any `Exception` or `KeyboardInterrupt` that
    escapes it is captured via `_record_crash` and then re-raised unchanged,
    so the process exits exactly as it does today. `SystemExit` passes
    through untouched."""
    try:
        yield
    except SystemExit:
        raise
    except BaseException as e:
        _record_crash(e)
        raise


def current_run_id() -> str | None:
    return _run_id


def reset_for_tests() -> None:
    """Clear all module state. Called by the autouse test fixture."""
    global _run_id, _root, _slug, _driver_name
    global _spec_id, _spec_content_hash, _attempt, _warned
    global _last_stage, _run_json_path, _run_start_monotonic
    with _lock:
        _run_id = None
        _root = None
        _slug = None
        _driver_name = None
        _spec_id = None
        _spec_content_hash = None
        _attempt = None
        _last_stage = None
        _run_json_path = None
        _run_start_monotonic = None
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
    global _last_stage
    with _lock:
        run_id = _run_id
        if run_id is None:
            return
        root, slug, driver_name = _root, _slug, _driver_name
        spec_id, spec_content_hash, attempt = _spec_id, _spec_content_hash, _attempt
        if event_type == "agent_call":
            _last_stage = stage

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


# --------------------------------------------------------------------------- #
# Spec bundle finalisation & root index
# --------------------------------------------------------------------------- #

def settings_snapshot(settings, *, gates: list[str], stack: str,
                      review_panel: int) -> dict:
    """Credential-free snapshot of the effective settings for one spec run.

    Built entirely from `Settings` fields (which hold no secrets -- Telegram
    credentials live only in the CLI's argparse namespace) plus
    `platform.python_version()`, `platform.platform()`, and `__version__`, so
    it is credential-free by construction. `gates`, `stack`, and
    `review_panel` are the values actually resolved for this spec (per-spec
    `verify:`/`review_panel:` can override the run-wide default), not
    `settings`' own fields. Reused by S-010 for the run-level `run.json`.
    """
    return {
        "harness_version": __version__,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "driver": getattr(settings.driver, "name", None),
        "review_model": settings.review_model,
        "coding_model": settings.coding_model,
        "review_panel": review_panel,
        "review_enabled": settings.review_enabled,
        "structure_gate_enabled": settings.structure_gate_enabled,
        "max_attempts": settings.max_attempts,
        "agent_timeout": settings.agent_timeout,
        "gate_timeout": settings.gate_timeout,
        "max_failure_chars": settings.max_failure_chars,
        "stack": stack,
        "gates": list(gates),
        "project_dir": str(Path(settings.project_dir).resolve()),
        "project_slug": project_slug(settings.project_dir),
        "state_dir": str(settings.state_dir),
        "debug": settings.debug,
        "debug_confirm": settings.debug_confirm,
        "telemetry_dir": (str(settings.telemetry_dir)
                          if settings.telemetry_dir is not None else None),
        "run_id": _run_id,
    }


def finalize_spec_bundle(spec, rec: dict, log_base: Path, settings, *,
                         gates: list[str], stack: str, review_panel: int) -> None:
    """Make this spec's telemetry directory a self-contained bundle: copy
    `log_base` (this run's `.harness/logs/<spec-id>/<run>/`) to `logs/`,
    and snapshot the spec text, its `state.json` record, and the effective
    settings alongside `events.jsonl`.

    A no-op before `begin_run` (nothing is written when no run is active).
    Idempotent: re-running for the same bundle overwrites the snapshot files
    and re-copies logs without error (`shutil.copytree(..., dirs_exist_ok=True)`).
    Best-effort: an `OSError` prints at most one warning and never raises.
    """
    with _lock:
        run_id, root, slug = _run_id, _root, _slug
    if run_id is None:
        return

    bundle = root / slug / spec.id / run_id
    try:
        bundle.mkdir(parents=True, exist_ok=True)
        if log_base.is_dir():
            shutil.copytree(log_base, bundle / "logs", dirs_exist_ok=True)
        bundle_spec = bundle / "spec.md"
        bundle_spec.write_bytes(spec.path.read_bytes())
        (bundle / "state-record.json").write_text(
            json.dumps(rec, indent=2), encoding="utf-8")
        snapshot = settings_snapshot(settings, gates=gates, stack=stack,
                                     review_panel=review_panel)
        (bundle / "settings.json").write_text(
            json.dumps(snapshot, indent=2), encoding="utf-8")
    except OSError as e:
        _warn_once(f"could not finalize telemetry bundle for {spec.id}: {e}")


def append_index(spec, rec: dict, settings) -> None:
    """Append one line to `<root>/index.jsonl` describing this spec's
    finalised bundle, so bundles across every project stay discoverable from
    one file. A no-op before `begin_run`. Best-effort: an `OSError` or a
    non-serialisable value prints at most one warning and never raises.
    """
    with _lock:
        run_id, root, slug = _run_id, _root, _slug
    if run_id is None:
        return

    bundle = root / slug / spec.id / run_id
    entry = {
        "timestamp": _timestamp(),
        "run_id": run_id,
        "project_slug": slug,
        "project_dir": str(Path(settings.project_dir).resolve()),
        "spec_id": spec.id,
        "spec_title": spec.title,
        "status": rec.get("status"),
        "attempts": rec.get("attempts"),
        "commit_sha": rec.get("commit"),
        "harness_version": __version__,
        "bundle_path": bundle.relative_to(root).as_posix(),
    }
    try:
        line = json.dumps(entry)
    except (TypeError, ValueError) as e:
        _warn_once(f"could not serialize index entry for {spec.id}: {e}")
        return

    path = root / "index.jsonl"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError as e:
        _warn_once(f"could not write index entry to {path}: {e}")
