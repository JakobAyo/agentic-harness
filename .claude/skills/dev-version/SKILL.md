---
name: dev-version
description: Mark the develop branch with a X.Y.Z.devN pre-release version so telemetry from unmerged work is attributable to it instead of looking like the last release. Sets __version__ in harness_core/__init__.py and commits it. Use when the user says "bump the version on develop", "mark this as a dev version", "pre-release marker", "I want telemetry for the unmerged commits", "separate the telemetry from the last release", or is about to test unreleased develop work and wants its telemetry distinguishable.
metadata:
  author: Jakob
  version: 1.0.0
---

# Dev version marker

Puts a `X.Y.Z.devN` pre-release marker into `__version__` on `develop`, so that
telemetry written while testing unmerged work is labelled distinctly from the
last released version.

## Why this exists

`harness_core/telemetry.py` stamps every event with `harness_version`, read
straight from `__version__` in `harness_core/__init__.py`
(`telemetry.py:535`, `:577`, `:659`). There is no git SHA or branch in the
event payload, so `harness_version` is the **only** discriminator between runs.

If `develop` keeps the released version while carrying unreleased commits,
test runs write events labelled e.g. `0.9.0` — indistinguishable from the real
`v0.9.0` telemetry. The marker makes them filterable before the merge decision
is taken.

## When to invoke

- User says: "bump the version on develop", "mark this as a dev version", "pre-release marker", "so I can see the telemetry for these commits", "separate this from the last release's data".
- `develop` has commits since the last tag and the user is about to test or run the harness against it.

Do **not** invoke for:
- Cutting an actual release — that is the `release` skill (source → develop → main, changelog, tag).
- A repo with no unreleased commits on `develop` (nothing to distinguish).

## Workflow

1. **Check the current state.** Confirm the working tree is clean
   (`git status --short`) and see where the version sits:
   ```bash
   python3 .claude/skills/release/scripts/prepare_release.py --status
   ```
   Note that this repo tags on `main`, so on `develop` `--status` reports an
   older tag than the newest one — cross-check with `git tag --sort=-v:refname | head -3`.

   If `__version__` already ends in `.devN`, the marker is in place. Decide
   whether it still names the right target version; usually nothing to do.

2. **Choose the target version.** Apply SemVer to the commits since the last
   release tag, exactly as the `release` skill does:
   - any `feat` commit → minor bump (`0.9.0` → `0.10.0`)
   - only `fix` / `docs` / `chore` → patch bump (`0.9.0` → `0.9.1`)
   - a breaking change → major bump

   The marker is that target plus `.dev0`, e.g. `0.10.0.dev0`. It is the
   *planned* next version, so if scope grows later the marker can be re-set to a
   higher target. Recommend the value; confirm with the user only when the bump
   level is genuinely ambiguous.

3. **Set the marker:**
   ```bash
   python3 .claude/skills/release/scripts/prepare_release.py --bump-dev 0.10.0.dev0
   ```
   The script rejects anything that is not `X.Y.Z.devN`, refuses a target that
   is already released as a tag, and is a no-op if the marker is already set.

4. **Run the test suite** — the marker is a code change like any other:
   ```bash
   python3 -m unittest discover -s tests
   ```

5. **Commit on `develop`**, version bump alone, nothing else staged:
   ```bash
   git add harness_core/__init__.py
   git commit -m "chore(version): mark develop as 0.10.0.dev0"
   ```

6. **Report.** State the new `harness_version` value that telemetry will now
   write, and that nothing was pushed. Do not update `CHANGELOG.md` — the
   marker is not a release, and the changelog entry belongs to the release that
   eventually ships these commits under the plain `X.Y.Z`.

## Interaction with the `release` skill

The marker is temporary and the release replaces it. `release` step 3 runs
`--bump X.Y.Z`, which only accepts plain semver and overwrites the `.devN`
string, so the tagged release always carries a clean version. Nothing extra has
to be undone before cutting a release — but the marker does tell the release
which version was planned.

## Important

- **Never tag a `.devN` version.** Tags are `vX.Y.Z` on `main` only; `--check`
  in the release flow enforces `tag == __version__`, which a marker would fail
  by construction.
- **Never push.** `develop` is shared; report the push command
  (`git push origin develop`) and let the user run it.
- **`CHANGELOG.md` stays untouched.** The `## [Unreleased]` section is where
  that work is described until the release names a version.
- **One commit, one file.** Keep the marker commit free of unrelated changes so
  it is trivial to read in the history and in `git log` around a telemetry
  window.

## Examples

### Example 1: testing unmerged develop work

User says: "I'm testing the last commits on develop, bump the version so I get
separate telemetry."

Actions:
1. `--status` → `__version__` `0.9.0`, five commits on `develop` since `v0.9.0`, several `feat`.
2. `feat` present → target `0.10.0`, marker `0.10.0.dev0`.
3. `--bump-dev 0.10.0.dev0`; tests green.
4. `git commit -m "chore(version): mark develop as 0.10.0.dev0"`.

Result: telemetry from the test runs is stamped `harness_version:
0.10.0.dev0`; the eventual release of the same commits writes `0.10.0`.

### Example 2: scope grew after the marker was set

User says: "this turned into a breaking change".

Actions: re-run `--bump-dev 1.0.0.dev0`, amend or add a second
`chore(version):` commit. Telemetry before and after the change is split across
two markers, which is accurate — they were different builds.

## Troubleshooting

### `error: vX.Y.Z is already released`

**Cause:** The target version already has a tag; a marker for it would collide
with released telemetry.
**Solution:** Pick the next unreleased version (the tag list is the authority:
`git tag --sort=-v:refname | head -3`).

### `--status` shows an older tag than the newest one

**Cause:** Expected. Tags sit on `main` merge commits, which are not ancestors
of `develop`, so `git describe` on `develop` finds an older tag.
**Solution:** Read the newest tag from `git tag --sort=-v:refname` instead; the
commit list from `--status` is still a superset of the unreleased work.

### Telemetry still shows the old version after the bump

**Cause:** The harness process was started before the bump, or an installed
copy of the package (not the working tree) is on `sys.path`.
**Solution:** Restart the run and confirm with
`python3 -c "import harness_core; print(harness_core.__version__)"` from the
repo root.

## References

- `.claude/skills/release/scripts/prepare_release.py` — `--status`,
  `--bump-dev X.Y.Z.devN` (this skill), `--bump X.Y.Z` and `--check vX.Y.Z`
  (the `release` skill).
- `harness_core/telemetry.py` — `harness_version` is written in the event
  envelope and in `settings_snapshot()`.
