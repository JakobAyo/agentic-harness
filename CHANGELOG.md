# Changelog

All notable changes to this project are documented here. The format is based
on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.4] - 2026-06-24

First public release.

### Added
- MIT `LICENSE` — the harness is now open source.
- `__version__` in `harness_core` and a `--version` CLI flag.
- `CHANGELOG.md`.

## [0.1.3] - 2026-06-24

### Added
- Optional Telegram mirror for unattended runs.
- Hard timeouts (`--agent-timeout`, `--gate-timeout`) and an `--allow-dirty`
  guard that refuses to run against a dirty git tree by default.

### Changed
- Rewrote the README with architecture diagrams and screenshots.

### Fixed
- Reviewer intro sentence and stronger anti-gaming rules (reject tautological
  tests, deleted tests, loosened configs).
- Report a commit SHA only when `HEAD` actually advances.

## [0.1.1] - 2026-06-18

### Added
- Stack-agnostic operation via multi-language stack profiles
  (node / python / rust / go / ...).
- Independent acceptance-criteria review agent (Opus 4.8).
- Per-task git commits with captured `git-committer` output.

[0.1.4]: https://github.com/JakobAyo/agentic-harness/releases/tag/v0.1.4
[0.1.3]: https://github.com/JakobAyo/agentic-harness/releases/tag/v0.1.3
[0.1.1]: https://github.com/JakobAyo/agentic-harness/releases/tag/v0.1.1
