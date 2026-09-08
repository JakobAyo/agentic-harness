# tests/ has no __init__.py, so pytest's default import mode roots each test
# module at tests/ instead of the repo root, and a bare `pytest` invocation
# (unlike `python -m pytest`) never adds the cwd to sys.path -- `harness_core`
# becomes unimportable. This file's mere presence at the repo root fixes that:
# pytest inserts its own directory onto sys.path when loading a root conftest.

import pytest

from harness_core import telemetry


@pytest.fixture(autouse=True)
def _isolate_telemetry(tmp_path, monkeypatch):
    """Reset telemetry module state and point it at a per-test temp directory,
    so the test suite never writes under the real platform telemetry default."""
    telemetry.reset_for_tests()
    monkeypatch.setenv("HARNESS_TELEMETRY_DIR", str(tmp_path))
    yield
    telemetry.reset_for_tests()
