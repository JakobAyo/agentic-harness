"""Configuration: built-in defaults, .env loading, and resolved Settings.

Precedence (highest first): explicit CLI flag > real environment variable /
.env value > built-in default. The .env loader never overwrites a variable
that is already present in the real environment, so exported shell vars win
over the file. Only `HARNESS_*` keys (plus `TERMINAL`) are taken from .env;
any other key in the file is ignored.

Stdlib only -- no python-dotenv dependency.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .driver import ClaudeDriver, PiDriver, get_driver

# --------------------------------------------------------------------------- #
# Built-in defaults
# --------------------------------------------------------------------------- #

DEFAULT_DRIVER = "claude"  # backend that invokes the coding agent (see .driver)
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_REVIEW = True  # run the acceptance-criteria review agent after gates pass
DEFAULT_REVIEW_PANEL = 1  # number of independent reviewers; 1 == today's single-reviewer behaviour
DEFAULT_STRUCTURE_GATE = True  # enforce the spec's `## Files` plan after gates pass
# measure which gates are already red on a clean tree before the coder's
# first attempt, so a spec is judged only on gates it could actually break
DEFAULT_BASELINE_GATES = True
DEFAULT_PACKAGE_MANAGER = "auto"  # node-only knob; ignored by other stacks
DEFAULT_STACK = "auto"            # auto-detect the stack profile from markers
DEFAULT_MIN_COVERAGE = 0          # 0 == off; positive N adds a coverage-fail gate
DEFAULT_PROJECT_DIR = "."
STATE_VERSION = 1
MAX_FAILURE_CHARS = 8000  # how much failing output to feed back to the model
DEFAULT_AGENT_TIMEOUT = 1800  # seconds per claude agent call (coder/review/commit)
DEFAULT_GATE_TIMEOUT = 900    # seconds per verification gate command
DEFAULT_DEBUG = False  # opt-in: run the coder step in an interactive terminal
# $TERMINAL fallback when unset -- the Debian/Ubuntu alternatives-managed
# generic terminal alias, present on most Linux desktops.
DEFAULT_TERMINAL = "x-terminal-emulator"
# opt-in: when a debug-mode reviewer step emits no usable verdict, ask the
# developer at the harness's own terminal instead of silently treating it as
# not-met. Only ever fires alongside HARNESS_DEBUG and a real TTY.
DEFAULT_DEBUG_CONFIRM = False

# Repo root = the directory that contains this package. The committed
# .env / .env.example live here.
REPO_ROOT = Path(__file__).resolve().parent.parent


# --------------------------------------------------------------------------- #
# .env loading
# --------------------------------------------------------------------------- #

# Only these keys are ever exported from a .env file. Everything the harness
# reads is namespaced `HARNESS_*`; the one exception is `$TERMINAL` (the
# --debug terminal emulator, see `env_defaults`). Anything else -- e.g. a
# cloned project's own API keys or settings sitting in its .env -- is ignored
# so it never leaks into the harness process or the gates/agents it spawns.
DOTENV_PREFIX = "HARNESS_"
DOTENV_EXTRA_KEYS = frozenset({"TERMINAL"})


def dotenv_key_allowed(key: str) -> bool:
    return key.startswith(DOTENV_PREFIX) or key in DOTENV_EXTRA_KEYS


def find_dotenv(path: Path | None = None) -> Path | None:
    """The .env file `load_dotenv` would read: `path` if given (whether or not
    it exists -- the caller decides how to report a missing explicit file),
    else `.env` in the current working directory, else in the repo root."""
    if path is not None:
        return Path(path)
    candidates = [Path.cwd() / ".env", REPO_ROOT / ".env"]
    return next((c for c in candidates if c.is_file()), None)


def load_dotenv(path: Path | None = None) -> dict:
    """Load harness settings from a .env file into os.environ.

    Only keys accepted by `dotenv_key_allowed` (`HARNESS_*` plus `TERMINAL`)
    are loaded; any other key is ignored, never exported. Returns the dict of
    allowed values found in the file. Existing environment variables are
    never overwritten (real env > .env). Supports blank lines, `# comment`
    lines, an optional `export ` prefix, and single/double quoted values. If
    `path` is given, only that file is read (a missing file loads nothing);
    otherwise see `find_dotenv`.
    """
    env_file = find_dotenv(path)
    if env_file is None or not env_file.is_file():
        return {}

    found: dict = {}
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key, val = key.strip(), val.strip()
        if not key or not dotenv_key_allowed(key):
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        found[key] = val
        os.environ.setdefault(key, val)  # real env wins
    return found


# --------------------------------------------------------------------------- #
# Typed env readers
# --------------------------------------------------------------------------- #

def env_str(key: str, default):
    val = os.environ.get(key)
    return val if val not in (None, "") else default


def env_int(key: str, default: int) -> int:
    val = os.environ.get(key)
    if val in (None, ""):
        return default
    try:
        return int(val)
    except ValueError:
        return default


def env_bool(key: str, default: bool) -> bool:
    val = os.environ.get(key)
    if val in (None, ""):
        return default
    return val.strip().lower() not in ("0", "false", "no", "off")


def parse_verify(val) -> list | None:
    """Parse HARNESS_VERIFY into a list of commands (None if unset).

    Commands are separated by newlines or a literal ``;;`` (so multiple gates
    fit on one .env line). Blank entries are dropped. An explicit value -- even
    a single command -- overrides the auto-detected gates entirely.
    """
    if val in (None, ""):
        return None
    cmds = [line.strip() for line in val.replace(";;", "\n").splitlines()
            if line.strip()]
    return cmds or None


def env_defaults() -> dict:
    """Resolve every env-overridable default (call after load_dotenv).

    `HARNESS_DRIVER` is resolved first since it decides the fallback defaults
    for `model`/`coding_model` below -- an unknown driver name fails fast here
    (see `.driver.get_driver`) rather than silently falling back to `claude`.
    Knobs meaningful to only one driver (permission modes, tool allowlists,
    each driver's own bin) are resolved unconditionally from their owning
    driver class so both are always available regardless of which is active;
    `cli.settings_from_args` picks the one that matches `driver_name`.
    """
    driver_name = env_str("HARNESS_DRIVER", DEFAULT_DRIVER)
    drv = get_driver(driver_name)
    return {
        "specs": env_str("HARNESS_SPECS", None),
        "project_dir": env_str("HARNESS_PROJECT_DIR", DEFAULT_PROJECT_DIR),
        "state_dir": env_str("HARNESS_STATE_DIR", None),
        "driver": driver_name,
        "model": env_str("HARNESS_MODEL", drv.default_review_model),
        "coding_model": env_str("HARNESS_CODING_MODEL", drv.default_coding_model),
        "review": env_bool("HARNESS_REVIEW", DEFAULT_REVIEW),
        # A panel smaller than 1 is nonsensical; clamp it to the single-reviewer floor.
        "review_panel": max(1, env_int("HARNESS_REVIEW_PANEL", DEFAULT_REVIEW_PANEL)),
        "structure_gate": env_bool("HARNESS_STRUCTURE_GATE", DEFAULT_STRUCTURE_GATE),
        "baseline_gates": env_bool("HARNESS_BASELINE_GATES", DEFAULT_BASELINE_GATES),
        "max_attempts": env_int("HARNESS_MAX_ATTEMPTS", DEFAULT_MAX_ATTEMPTS),
        # These two knob pairs are each meaningful to only one driver --
        # permission modes to `claude`, tool allowlists to `pi` -- so their
        # defaults always come from that specific driver class, never the
        # active `drv`, which may be the other one.
        "permission_mode": env_str("HARNESS_PERMISSION_MODE",
                                   ClaudeDriver.default_permission_modes["write"]),
        "review_permission_mode": env_str("HARNESS_REVIEW_PERMISSION_MODE",
                                          ClaudeDriver.default_permission_modes["read"]),
        "coder_tools": env_str("HARNESS_CODER_TOOLS", PiDriver.default_tools["write"]),
        "review_tools": env_str("HARNESS_REVIEW_TOOLS", PiDriver.default_tools["read"]),
        "claude_bin": env_str("HARNESS_CLAUDE_BIN", ClaudeDriver.default_bin),
        "pi_bin": env_str("HARNESS_PI_BIN", PiDriver.default_bin),
        "package_manager": env_str("HARNESS_PACKAGE_MANAGER", DEFAULT_PACKAGE_MANAGER),
        "stack": env_str("HARNESS_STACK", DEFAULT_STACK),
        # Negative values are nonsensical thresholds; treat them as off, same
        # as env_int already does for a non-numeric value.
        "min_coverage": max(0, env_int("HARNESS_MIN_COVERAGE", DEFAULT_MIN_COVERAGE)),
        "verify": parse_verify(os.environ.get("HARNESS_VERIFY")),
        "max_failure_chars": env_int("HARNESS_MAX_FAILURE_CHARS", MAX_FAILURE_CHARS),
        "agent_timeout": env_int("HARNESS_AGENT_TIMEOUT", DEFAULT_AGENT_TIMEOUT),
        "gate_timeout": env_int("HARNESS_GATE_TIMEOUT", DEFAULT_GATE_TIMEOUT),
        "debug": env_bool("HARNESS_DEBUG", DEFAULT_DEBUG),
        # $TERMINAL follows the same convention as x-terminal-emulator itself:
        # unset/empty falls back to the documented default.
        "terminal": env_str("TERMINAL", DEFAULT_TERMINAL),
        "debug_confirm": env_bool("HARNESS_DEBUG_CONFIRM", DEFAULT_DEBUG_CONFIRM),
        # Telegram mirror: only active when both creds are present (see cli).
        "telegram": env_bool("HARNESS_TELEGRAM", True),
        "telegram_token": env_str("HARNESS_TELEGRAM_TOKEN", None),
        "telegram_chat_id": env_str("HARNESS_TELEGRAM_CHAT_ID", None),
        "telemetry_dir": env_str("HARNESS_TELEMETRY_DIR", None),
        # Local-only diagnostics, on by default; 0/false/off/no disables it.
        "telemetry": env_bool("HARNESS_TELEMETRY", True),
    }


# --------------------------------------------------------------------------- #
# Resolved settings (replaces the argparse Namespace passed around the runner)
# --------------------------------------------------------------------------- #

@dataclass
class Settings:
    specs: Path
    project_dir: Path
    state_dir: Path
    logs_root: Path
    model: str
    coding_model: str
    review_enabled: bool
    review_panel: int
    structure_gate_enabled: bool
    max_attempts: int
    driver: ClaudeDriver
    claude_bin: str
    package_manager: str
    stack: str
    min_coverage: int
    verify_override: list[str] | None
    max_failure_chars: int
    agent_timeout: int
    gate_timeout: int
    debug: bool
    terminal: str
    debug_confirm: bool
    telemetry_dir: Path | None = None
    baseline_gates_enabled: bool = True
    telemetry_enabled: bool = True

    @property
    def state_path(self) -> Path:
        return self.state_dir / "state.json"

    @property
    def review_model(self) -> str:
        """Model used by the acceptance-criteria review agent."""
        return self.model
