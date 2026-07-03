---
name: pr-description
description: Draft the pull request title and body for a feature branch, following this repo's fixed template, once a harness.py run (or a batch of task work) is finished. Reads git history only -- it does NOT push, create, or edit any pull request itself. Use when asked to "write the PR description", "draft the PR message", "generate the pull request text for this branch", or when the harness has finished a run and needs PR copy for the commits it made.
metadata:
  author: Jakob
  version: 1.0.0
---

# PR description

Writes the **text** of a pull request -- title and body only -- for the
commits on the current branch, following one fixed template every time.
Everything else (`git push`, `gh pr create`, choosing when to run this) is
someone else's job: the harness, a hook, or the person invoking this skill.
This skill never runs `git push` or `gh`, and never stages, commits, or edits
any file in the target repo.

## When to invoke

- A harness.py run just finished (all tasks in the batch passed and were
  committed) and something needs PR copy for the resulting branch.
- Anyone asks to "draft the PR description", "write the PR message", or
  "generate the pull request text" for the current branch.

Do **not** invoke this to actually open a PR -- it produces text only. The
caller is responsible for `git push` / `gh pr create` using that text.

## Inputs

- **Base branch** (optional). If not given, auto-detected in this order:
  `origin/develop`, `develop`, `origin/main`, `main`. Pass it explicitly if
  the caller names one (e.g. "base branch is main").

## Workflow

1. **Collect the commits.** Run the collection script from the *target*
   repo's working directory (not this skill's own repo, unless that's what's
   being worked on):
   ```bash
   python3 <path-to-this-skill>/scripts/collect_commits.py [--base <ref>]
   ```
   This prints JSON: the resolved base, the merge-base sha, and every commit
   since it (oldest first), each with its short sha, subject line, and a
   `spec` field pulled from a `Spec: <id>` trailer if present (the trailer
   `harness_core/git.py` adds when it commits a passed task). Commits without
   that trailer still appear, with `spec: null`.

   If the script errors (e.g. no base branch found), report the error and
   ask which base branch to diff against rather than guessing.

2. **Compose the PR text**, using judgment for the prose but the *exact*
   section structure below every time:

   - **Title** (line 1): a concise, imperative summary of the whole batch of
     work -- not a single task's title. Synthesize it from the commit
     subjects/specs, the same way you'd write a squash-merge summary. No
     trailing period, no conventional-commit prefix required.
   - **Summary**: 2-4 sentences of prose covering what changed and why,
     synthesized from the commits -- not a mechanical restatement of the
     table below it.
   - **Tasks Completed**: one row per commit collected in step 1, in the
     order returned (oldest first). Use `spec` for the Spec column (`--` if
     null). For the Title column, strip a leading `<spec> ` prefix from the
     subject if the subject starts with that exact spec id (harness commits
     are `"<task.id> <task.title>"`); otherwise use the subject as-is.

3. **Output.** Your final message must be *only* the PR text below --
   title, blank line, then body -- with no preamble, no code fence, and no
   commentary before or after it. The caller captures your last message
   verbatim as the PR content.

## Fixed template

Every PR description this skill produces has exactly this shape:

```
<PR title line>

## Summary

<2-4 sentences of prose>

## Tasks Completed

| Spec | Title | Commit |
|------|-------|--------|
| <spec or --> | <title> | <short sha> |
| ... | ... | ... |
```

## Example

Given the script output:
```json
{
  "base": "main",
  "merge_base": "8acd8e9",
  "commits": [
    {"sha": "f2c60c5", "subject": "T-001 Add OAuth2 login flow", "spec": "T-001"},
    {"sha": "3feea32", "subject": "T-002 Add refresh token rotation", "spec": "T-002"}
  ]
}
```

The final message (and *only* the final message) should be:

```
Add OAuth2 login with refresh token rotation

## Summary

Introduces OAuth2 as a login option and adds automatic refresh token
rotation so sessions stay valid without re-prompting users. Both pieces
land together since the rotation logic depends on the OAuth2 token
exchange added in the first task.

## Tasks Completed

| Spec | Title | Commit |
|------|-------|--------|
| T-001 | Add OAuth2 login flow | f2c60c5 |
| T-002 | Add refresh token rotation | 3feea32 |
```

## Important

- **Text only.** Never run `git push`, `gh pr create`, `gh pr edit`, or any
  command that mutates git state or talks to GitHub. If asked to also open
  the PR, do the drafting per this skill, then say that opening it is outside
  this skill's scope.
- **No commits without commits.** If `collect_commits.py` returns an empty
  `commits` list, say so and stop rather than inventing a plausible-looking
  PR body.
- **Same shape every time.** Don't add, remove, or rename sections based on
  how much or how little happened -- the fixed template is the point.
