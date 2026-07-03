# tests/ has no __init__.py, so pytest's default import mode roots each test
# module at tests/ instead of the repo root, and a bare `pytest` invocation
# (unlike `python -m pytest`) never adds the cwd to sys.path -- `harness_core`
# becomes unimportable. This file's mere presence at the repo root fixes that:
# pytest inserts its own directory onto sys.path when loading a root conftest.
