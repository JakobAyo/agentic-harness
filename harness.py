#!/usr/bin/env python3
"""Entry point for the agentic React coding harness.

The implementation lives in the `harness_core` package, split by
responsibility (config, frontmatter, specs, state, environment, commands,
driver, agent, git, runner, cli). This file just wires `python3 harness.py`
to the CLI. Stdlib only -- no pip install required.
"""

from __future__ import annotations

import sys

from harness_core.cli import main

if __name__ == "__main__":
    sys.exit(main())
