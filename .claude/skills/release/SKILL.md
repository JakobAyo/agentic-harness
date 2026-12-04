---
name: release
description: Cut a new versioned release of the agentic-harness repo following its git-flow and tagging conventions. Bumps __version__ in harness_core/__init__.py, adds a Keep a Changelog entry to CHANGELOG.md, merges the source branch into develop then develop into main with --no-ff, runs the test suite, and creates an annotated vX.Y.Z tag on main. Use when the user says "cut a release", "new version", "release X.Y.Z", "bump the version", "tag a release", "prepare a release", "ship a new version", or "do the release steps".
metadata:
  author: Jakob
  version: 1.0.0
---

# Release

Cuts a new version of **agentic-harness** end to end, exactly the way the repo's
history already does it: version bump, changelog, `develop` → `main` git-flow
merges, test gate, and an annotated tag on `main`. The goal is a release that is
indistinguishable from the hand-made `v0.1.4` / `v0.2.0` releases.

## When to invoke

- User says: "cut a release", "release 0.3.0", "new version", "bump the version", "tag a release", "prepare a release", "ship it".
- A feature branch has merged (or is ready to merge) and its work should become a tagged version.

Do **not** invoke for:
- A single regular commit — just commit it. Use the `git-committer` agent or plain `git commit`.
- Editing `CHANGELOG.md` prose without cutting a version.
- Marking `develop` with a pre-release version for telemetry, without releasing anything — that is the `dev-version` skill.

## Inputs

Confirm these before touching anything (batch into one `AskUserQuestion` if unclear):

1. **Version number.** Recommend it from SemVer, do not silently pick it — see step 2.
2. **Scope.** Full release (source → develop → main + tag) or merge-to-develop-only (tag later). Default: full release, since a tag needs `main`.
3. **Push or local-only.** Default **local-only**, then report the push commands. Pushing to shared `develop`/`main` is outward-facing — never push unless the user says so.

## Workflow

1. **Preconditions.** Confirm the working tree is clean (`git status --short`). Identify the source branch (usually the just-merged feature branch or `develop`), the current version, and the last tag:
   ```bash
   python3 .claude/skills/release/scripts/prepare_release.py --status
   ```
   This prints current `__version__`, the latest tag, and every commit since that tag.

2. **Choose the version (SemVer).** Read the commits-since-last-tag from step 1 and apply [SemVer](https://semver.org). If `__version__` is a `X.Y.Z.devN` pre-release marker (set by the `dev-version` skill while develop was being tested), `X.Y.Z` is the version that was planned — sanity-check it against the commits rather than adopting it blindly. Then:
   - any `feat` commit → **minor** bump (`0.1.4` → `0.2.0`)
   - only `fix` / `docs` / `chore` → **patch** bump (`0.2.0` → `0.2.1`)
   - a breaking change → **major** bump
   Recommend the result and confirm with the user. `__version__` **must** equal the tag (`harness_core/__init__.py` says so).

3. **Bump the version.** Set `__version__` in `harness_core/__init__.py`:
   ```bash
   python3 .claude/skills/release/scripts/prepare_release.py --bump X.Y.Z
   ```
   `--bump` only accepts plain `X.Y.Z`, so this also clears any `.devN` marker.

4. **Update `CHANGELOG.md`.** Follow the existing Keep a Changelog format exactly:
   - Insert a new `## [X.Y.Z] - YYYY-MM-DD` section **above** the previous version. Use today's date (check the environment's current date; do not guess).
   - Group the commits since the last tag under `### Added` / `### Changed` / `### Fixed` / `### Removed`. Write user-facing prose, not raw commit subjects.
   - Add a link reference at the bottom next to the others:
     `[X.Y.Z]: https://github.com/JakobAyo/agentic-harness/releases/tag/vX.Y.Z`

5. **Commit release prep** on the source branch:
   ```bash
   git add harness_core/__init__.py CHANGELOG.md
   git commit -m "chore(release): X.Y.Z"
   ```

6. **Merge source → develop** (`--no-ff`, so the merge commit is preserved):
   ```bash
   git branch --force develop origin/develop   # ensure a local develop exists
   git checkout develop
   git merge --no-ff <source-branch> -m "Merge branch '<source-branch>' into develop"
   ```

7. **Merge develop → main** (`--no-ff`), with the release-marked merge message the repo uses:
   ```bash
   git checkout main
   git merge --no-ff develop -m "Merge branch 'develop' (vX.Y.Z)"
   ```

8. **Test gate — run before tagging.** The suite must be green on `main`:
   ```bash
   python3 -m pytest -q
   ruff check .
   ```
   Use pytest, not `unittest discover`: only pytest loads `conftest.py`, which
   keeps the suite from writing into your real telemetry directory. If anything
   fails, STOP and report — do not tag a red release.

9. **Annotated tag on `main`.** Tags live on `main`, never on `develop`. Match the `vX.Y.Z — summary` message style:
   ```bash
   git tag -a vX.Y.Z -m "vX.Y.Z — <one-line summary of the release>"
   ```
   Verify it landed and matches the code:
   ```bash
   python3 .claude/skills/release/scripts/prepare_release.py --check vX.Y.Z
   ```

10. **Report.** Show the final graph (`git log --oneline --graph --decorate -8 main`), confirm nothing was pushed, and give the push commands in order:
    ```bash
    git push origin develop
    git push origin main
    git push origin vX.Y.Z
    ```

## Important

- **Tag on `main`, not `develop`.** Every prior tag sits on a `Merge branch 'develop'` commit on `main`. This is non-negotiable — it is the repo's release convention.
- **`__version__` must equal the tag.** `harness_core/__init__.py` is the single source of truth; a mismatch is a broken release. Step 9's `--check` enforces it.
- **Never push unless explicitly told.** `develop` and `main` are shared. Default is local-only; report the push commands and let the user run them.
- **Test gate is mandatory** (step 8). No tag on a failing suite.
- **Always `--no-ff`.** The history relies on real merge commits, not fast-forwards.
- **Annotated tags only** (`git tag -a`), matching the latest tag's type.

## Examples

### Example 1: feature branch just merged, cut a minor release

User says: "cut a release for the branch I just merged"

Actions:
1. `prepare_release.py --status` → current `0.2.0`, last tag `v0.2.0`, commits since include `feat(...)`.
2. Recommend `0.3.0` (a `feat` is present); user confirms.
3. `--bump 0.3.0`; add `## [0.3.0] - <today>` to `CHANGELOG.md` + link ref.
4. `git commit -m "chore(release): 0.3.0"`.
5. Merge source → develop → main (`--no-ff`), main merge message `Merge branch 'develop' (v0.3.0)`.
6. `python3 -m pytest -q` → all pass.
7. `git tag -a v0.3.0 -m "v0.3.0 — <summary>"`; `--check v0.3.0` passes.

Result: `v0.3.0` annotated tag on `main`, version and changelog in sync, nothing pushed until the user runs the three `git push` commands.

## Troubleshooting

### `--check` reports a version/tag mismatch

**Cause:** `__version__` was not bumped, or the tag name doesn't match it.
**Solution:** Re-run `--bump X.Y.Z`, amend the `chore(release)` commit, re-tag with the matching `vX.Y.Z`.

### `git merge` fast-forwards instead of making a merge commit

**Cause:** `--no-ff` was omitted.
**Solution:** `git reset --hard` the branch back and redo the merge with `--no-ff`.

### Local `develop` is missing or stale

**Cause:** No local tracking branch, or it diverged from `origin/develop`.
**Solution:** `git branch --force develop origin/develop` before the develop merge (step 6).

## References

- `scripts/prepare_release.py` — `--status` (current version, last tag, commits since), `--bump X.Y.Z` (edit `__version__`), `--check vX.Y.Z` (verify tag matches `__version__`), `--bump-dev X.Y.Z.devN` (the `dev-version` skill's between-releases marker).
- `.claude/skills/dev-version/SKILL.md` — the pre-release marker carried on `develop` between releases.
