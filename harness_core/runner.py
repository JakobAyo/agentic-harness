"""The per-spec feedback loop and the overall run orchestration."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

from .agent import GATE_SECTION_SEPARATOR, build_prompt, invoke_agent
from .commands import run_command
from .config import Settings
from .docs import update_changelog, update_readme_best_effort
from .environment import resolve_profile
from .git import (
    checkout_branch, current_branch, git_commit, is_git_repo, merge_branch,
    tree_fingerprint, working_tree_clean, working_tree_diff,
)
from .reporter import Reporter
from .review import review_acceptance
from .state import State
from .specs import Spec, review_required
from .structure import has_enforceable_structure, review_structure
from . import telemetry


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def resolve_gates(settings: Settings) -> list[str]:
    """Base gates for the run (CLI/.env override beats auto-detection)."""
    if settings.verify_override:
        return settings.verify_override
    profile = resolve_profile(settings.project_dir, settings.stack)
    return profile.gates(settings.project_dir, settings.package_manager, settings.min_coverage)


def _run_gates(verify_cmds: list[str], project_dir: Path, log_base: Path,
              attempt: int | str, gate_timeout: int,
              reporter: Reporter, *, baseline: bool = False) -> tuple[bool, str | None, list[str]]:
    """Run every gate (no early exit), aggregating all failures into one report.

    `attempt` names this run in log filenames: an int produces the normal
    "attempt-N.verify-idx.log", a str is used verbatim as the label (the
    baseline pass -- see S-018 -- uses "baseline"). `baseline` tags the
    emitted `gate_run` telemetry event so a pre-attempt baseline measurement
    stays distinguishable in the log from a normal attempt's gate run.

    Returns (all_passed, failure_report, failed_cmds).
    """
    label = attempt if isinstance(attempt, str) else f"attempt-{attempt}"
    failed_cmds: list[str] = []
    sections: list[str] = []
    for idx, cmd in enumerate(verify_cmds):
        vlog = log_base / f"{label}.verify-{idx}.log"
        t0 = time.monotonic()
        code, output = run_command(cmd, project_dir, vlog, gate_timeout)
        elapsed = time.monotonic() - t0
        reporter.verify_result(cmd, code == 0, code, elapsed, vlog)
        try:
            telemetry.emit(
                "gate_run", cmd=cmd, index=idx, exit_code=code,
                passed=code == 0, duration_s=elapsed, output_chars=len(output),
                log_path=str(vlog.resolve()), baseline=baseline,
            )
        except Exception:
            pass
        if code != 0:
            failed_cmds.append(cmd)
            sections.append(f"$ {cmd}\n(exit {code})\n\n{output}")

    if not sections:
        return True, None, []
    return False, GATE_SECTION_SEPARATOR.join(sections), failed_cmds


_DIFF_CAP_BYTES = 5_000_000
_DIFF_TRUNCATION_LINE = "[HARNESS: diff truncated at 5000000 bytes]\n"


def _cap_diff_text(text: str) -> str:
    """Cut `text` to `_DIFF_CAP_BYTES` UTF-8 bytes, ending with a truncation
    marker line when it was too long."""
    data = text.encode("utf-8", errors="replace")
    if len(data) <= _DIFF_CAP_BYTES:
        return text
    marker = _DIFF_TRUNCATION_LINE.encode("utf-8")
    kept = data[: _DIFF_CAP_BYTES - len(marker)]
    return kept.decode("utf-8", errors="ignore") + _DIFF_TRUNCATION_LINE


def _write_attempt_diff(project_dir: Path, diff_path: Path) -> Path | None:
    """Best-effort: write `diff_path` with the coder's working-tree diff
    against HEAD, capped at `_DIFF_CAP_BYTES`. `None` on any failure."""
    try:
        diff_path.parent.mkdir(parents=True, exist_ok=True)
        diff_path.write_text(_cap_diff_text(working_tree_diff(project_dir)),
                             encoding="utf-8")
        return diff_path
    except Exception:
        return None


def _files_changed(before: dict[str, str], after: dict[str, str]) -> int:
    """Count paths whose fingerprint differs (added, removed, or modified)
    between two `tree_fingerprint` snapshots."""
    keys = set(before) | set(after)
    return sum(1 for k in keys if before.get(k) != after.get(k))


# A spec is "stalled" once this many consecutive attempts each changed zero
# files and repeated the previous attempt's failure report at or above
# STALL_SIMILARITY_THRESHOLD -- see S-016. Calibrated from a real stuck run:
# attempts there measured similarity 0.904, 1.0, 0.9999, 0.9999 with
# files_changed_by_coder == 0 throughout (~$3.80 and 18 minutes of retries
# with byte-identical diffs), while a genuine change of failure in the same
# run measured 0.009 -- comfortably below the threshold.
STALL_THRESHOLD_ATTEMPTS = 3
STALL_SIMILARITY_THRESHOLD = 0.95


def _emit_spec_outcome(*, status: str, attempt: int, settings: Settings,
                       commit: str | None, spec_t0: float,
                       failed_cmds: list[str], structure_ok: bool | None,
                       review_ok: bool | None, log_base: Path,
                       stalled: bool = False) -> None:
    """Emit the one `spec_outcome` event for a spec run. Never raises -- a
    failure here must never change what `process_spec` returns or stores.

    `stalled` distinguishes a spec aborted early because the coder stopped
    making progress (see STALL_THRESHOLD_ATTEMPTS) from one that simply ran
    out of attempts -- both are `status="failed"`, but only the former sets
    this.
    """
    try:
        branch = None
        if is_git_repo(settings.project_dir):
            branch = current_branch(settings.project_dir)
        telemetry.emit(
            "spec_outcome",
            status=status,
            attempts_used=attempt,
            max_attempts=settings.max_attempts,
            commit_sha=commit,
            branch=branch,
            total_wall_s=time.monotonic() - spec_t0,
            last_failed_cmds=failed_cmds,
            structure_ok=structure_ok,
            review_ok=review_ok,
            log_dir=str(log_base.resolve()),
            stalled=stalled,
        )
    except Exception:
        pass


def _state_exclusions(settings: Settings) -> list[str]:
    """Project-relative path(s) of the harness state dir, for the commit
    step to keep out of the index. Empty when the state dir lives outside
    the project (nothing to exclude beyond the default `.harness/`)."""
    try:
        rel = settings.state_dir.resolve().relative_to(settings.project_dir.resolve())
    except (ValueError, OSError):
        return []
    return [rel.as_posix()] if rel.parts else []


def process_spec(spec: Spec, verify_cmds: list[str], state: State,
                 settings: Settings, reporter: Reporter,
                 stack_name: str | None = None) -> str:
    reporter.spec_header(spec, verify_cmds)

    spec_t0 = time.monotonic()
    run_ts = _now()
    log_base = settings.logs_root / spec.id / run_ts
    rec = state.record(spec.id)
    rec.update(status="in_progress", content_hash=spec.content_hash,
               title=spec.title, updated_at=run_ts)
    rec.setdefault("attempts_log", [])
    panel = spec.review_panel if spec.review_panel is not None else settings.review_panel

    telemetry.set_spec_context(spec.id, spec.content_hash)
    try:
        failure_history: list[dict] = []
        attempt = 0
        failed_cmds: list[str] = []
        structure_ok: bool | None = None
        review_ok: bool | None = None
        prev_normalized_report: str | None = None
        prev_report_hash: str | None = None
        stall_streak = 0

        # Baseline (S-018): before the coder ever touches the tree, measure
        # which of this spec's gates are already red so a pre-existing
        # failure (broken on the clean tree, not something the coder caused)
        # never counts against an attempt. Only meaningful on a clean tree --
        # a dirty one could already carry the coder's (or a prior run's)
        # changes, which would make "baseline" a lie -- and only once per
        # spec, never re-measured between its own attempts.
        baseline_failed_cmds: set[str] = set()
        if settings.baseline_gates_enabled:
            if is_git_repo(settings.project_dir) and working_tree_clean(settings.project_dir):
                reporter.baseline_start()
                _, _, baseline_failed = _run_gates(
                    verify_cmds, settings.project_dir, log_base, "baseline",
                    settings.gate_timeout, reporter, baseline=True,
                )
                baseline_failed_cmds = set(baseline_failed)
                reporter.baseline_result(baseline_failed)
            elif is_git_repo(settings.project_dir):
                reporter.baseline_skipped("working tree has uncommitted changes")

        for attempt in range(1, settings.max_attempts + 1):
            telemetry.set_attempt(attempt)
            reporter.attempt_start(attempt, settings.max_attempts, settings.coding_model)
            attempt_ts = _now()
            attempt_t0 = time.monotonic()
            claude_log = log_base / f"attempt-{attempt}.claude.log"

            # Fingerprint the working tree immediately before/after the coder
            # step so `files_changed_by_coder` reflects only its own work,
            # not what the gates build afterwards. Best-effort throughout:
            # a failure here must never affect the retry loop.
            project_is_git = is_git_repo(settings.project_dir)
            before_fp: dict[str, str] | None = None
            if project_is_git:
                try:
                    before_fp = tree_fingerprint(settings.project_dir)
                except Exception:
                    before_fp = None

            t0 = time.monotonic()
            ok_agent, _ = invoke_agent(
                build_prompt(spec, failure_history,
                             settings.max_failure_chars, stack_name),
                settings.project_dir, settings.coding_model, access="write",
                bin=settings.claude_bin, driver=settings.driver, log_path=claude_log,
                timeout=settings.agent_timeout, log_composition=True,
                debug=settings.debug, terminal=settings.terminal,
                stage="coder",
            )
            reporter.model_done(ok_agent, time.monotonic() - t0, claude_log)

            diff_path: str | None = None
            files_changed_by_coder: int | None = None
            if project_is_git:
                try:
                    after_fp = tree_fingerprint(settings.project_dir)
                    files_changed_by_coder = _files_changed(before_fp or {}, after_fp)
                except Exception:
                    files_changed_by_coder = None
                written = _write_attempt_diff(
                    settings.project_dir, log_base / f"attempt-{attempt}.diff")
                diff_path = str(written.resolve()) if written else None

            verify_ok, failure_report, failed_cmds = _run_gates(
                verify_cmds, settings.project_dir, log_base, attempt,
                settings.gate_timeout, reporter,
            )
            # Subtract the baseline: a gate that was already red before this
            # spec ran doesn't count against this attempt (S-018). The human
            # still sees every gate's raw result above (reporter.verify_result
            # in _run_gates ran unfiltered); only the pass/fail decision and
            # what the coder is told changes.
            if failure_report is not None and baseline_failed_cmds:
                report_by_cmd = dict(
                    zip(failed_cmds, failure_report.split(GATE_SECTION_SEPARATOR)))
                effective_failed_cmds = [c for c in failed_cmds
                                        if c not in baseline_failed_cmds]
                preexisting_failing = [c for c in failed_cmds
                                       if c in baseline_failed_cmds]
                verify_ok = not effective_failed_cmds
                failed_cmds = effective_failed_cmds
                if verify_ok:
                    failure_report = None
                else:
                    failure_report = GATE_SECTION_SEPARATOR.join(
                        report_by_cmd[c] for c in effective_failed_cmds)
                    if preexisting_failing:
                        failure_report += (
                            "\n\n---\n\nThe following gate(s) were already failing "
                            "before this spec started (measured at baseline, on the "
                            "clean tree) and are NOT this spec's job to fix -- do not "
                            "try to fix them or weaken them to make them pass:\n"
                            + "\n".join(f"- {c}" for c in preexisting_failing)
                        )
            gates_ok = verify_ok

            # Structure gate: once the command gates are green, check the coder
            # followed the spec's `## Files` plan (right file edited in place, no
            # duplicate, no silent restructuring). It sits *before* the acceptance
            # review in the escalation ladder -- a structurally-wrong changeset is
            # not worth a functional review yet -- and its FAIL flows back like any
            # gate failure. Runs only when: globally enabled, the spec's `type`
            # doesn't skip reviews, the project is a git repo (needed to diff the
            # changeset), and the spec actually declares an enforceable `## Files`.
            structure_ok = None
            if (verify_ok and settings.structure_gate_enabled
                    and review_required(spec.type)
                    and is_git_repo(settings.project_dir)
                    and has_enforceable_structure(spec.body)):
                slog = log_base / f"attempt-{attempt}.structure.log"
                reporter.structure_start(settings.review_model)
                t0 = time.monotonic()
                structure_ok, findings, structure_verdict = review_structure(
                    spec, settings.project_dir, settings.review_model,
                    settings.claude_bin, settings.driver, slog,
                    settings.max_failure_chars, settings.agent_timeout,
                    settings.debug, settings.terminal, settings.debug_confirm,
                )
                reporter.structure_result(structure_ok, time.monotonic() - t0, slog,
                                          structure_verdict)
                if not structure_ok:
                    verify_ok = False
                    failure_report = (
                        "The spec's `## Files` plan was NOT followed. Edit the files "
                        "it tags in place instead of duplicating or restructuring "
                        "them; if a needed file is genuinely missing from the plan, "
                        "make the minimal change and say so. Findings:\n\n"
                        + (findings or "")
                    )

            # Acceptance-criteria review: an independent agent only runs once the
            # command gates are green, and its FAIL flows back like a gate failure.
            # The global switch (settings.review_enabled) is the master; a spec's
            # `type` can additionally skip it (see specs.review_required).
            review_ok = None
            if verify_ok and settings.review_enabled and review_required(spec.type):
                rlog = log_base / f"attempt-{attempt}.review.log"
                reporter.review_start(settings.review_model, panel)
                t0 = time.monotonic()
                review_ok, findings, verdicts = review_acceptance(
                    spec, settings.project_dir, settings.review_model,
                    settings.claude_bin, settings.driver, rlog,
                    settings.max_failure_chars, settings.agent_timeout,
                    panel, settings.debug, settings.terminal, settings.debug_confirm,
                )
                elapsed = time.monotonic() - t0
                reporter.review_panel(verdicts)
                reporter.review_result(review_ok, elapsed, rlog, verdicts)
                if not review_ok:
                    verify_ok = False
                    failure_report = (
                        "An independent reviewer judged the acceptance criteria "
                        "NOT yet met. Its findings (address every unmet criterion):"
                        "\n\n" + (findings or "")
                    )

            rec["attempts_log"].append({
                "attempt": attempt, "time": attempt_ts, "ok": verify_ok,
                "failed_cmds": failed_cmds, "structure_ok": structure_ok,
                "review_ok": review_ok, "claude_log": str(claude_log),
            })

            normalized_report, report_hash = telemetry.failure_signature(failure_report)
            similarity_to_prev = telemetry.similarity(prev_normalized_report,
                                                       normalized_report)
            identical_to_prev = (
                None if report_hash is None or prev_report_hash is None
                else report_hash == prev_report_hash
            )
            try:
                telemetry.emit(
                    "attempt_end",
                    attempt=attempt, coder_ok=ok_agent, gates_ok=gates_ok,
                    structure_ok=structure_ok, review_ok=review_ok,
                    passed=verify_ok, failed_cmds=failed_cmds,
                    attempt_wall_s=time.monotonic() - attempt_t0,
                    diff_path=diff_path,
                    files_changed_by_coder=files_changed_by_coder,
                    failure_report_chars=(len(failure_report)
                                          if failure_report is not None else None),
                    failure_report_hash=report_hash,
                    failure_similarity_to_previous=similarity_to_prev,
                    identical_to_previous=identical_to_prev,
                )
            except Exception:
                pass
            prev_normalized_report, prev_report_hash = normalized_report, report_hash

            # No-progress streak: an attempt only extends it when the coder
            # touched no files AND the failure repeated (near-)identically --
            # anything else (a file changed, or a materially different
            # failure) resets it, so a later stall still needs the full
            # STALL_THRESHOLD_ATTEMPTS run to trigger.
            stalled_this_attempt = (
                files_changed_by_coder == 0
                and similarity_to_prev is not None
                and similarity_to_prev >= STALL_SIMILARITY_THRESHOLD
            )
            stall_streak = stall_streak + 1 if stalled_this_attempt else 0

            if verify_ok:
                commit = None
                if is_git_repo(settings.project_dir):
                    commit_log = log_base / f"attempt-{attempt}.commit.log"
                    commit = git_commit(
                        settings.project_dir,
                        f"{spec.id} {spec.title}",
                        spec.id,
                        settings.coding_model,
                        settings.claude_bin,
                        settings.driver,
                        commit_log,
                        settings.agent_timeout,
                        settings.debug,
                        settings.terminal,
                        exclude_paths=_state_exclusions(settings),
                    )
                    if commit is not None:
                        reporter.committed(commit)
                    elif working_tree_clean(settings.project_dir):
                        reporter.committed(None)
                    else:
                        # The coder's (or gates'/reviewer's) changes are real
                        # and still sitting in the working tree -- HEAD just
                        # never moved. Treating this as a pass would let the
                        # next spec's coder run on top of uncommitted work, or
                        # lose it to a later `git clean`. Fail the attempt
                        # instead, exactly like a gate or review failure.
                        reporter.commit_uncommitted(commit_log)
                        verify_ok = False
                        failure_report = (
                            "The commit step did not create a commit, and the "
                            "working tree still has uncommitted changes -- this "
                            "spec's work was never committed. Commit it now. "
                            f"See the commit step's log: {commit_log}"
                        )
                else:
                    reporter.commit_skipped()

                if verify_ok:
                    rec.update(status="passed", attempts=attempt, commit=commit,
                               updated_at=_now())
                    state.save()
                    reporter.spec_passed(spec, attempt)
                    _emit_spec_outcome(
                        status="passed", attempt=attempt, settings=settings,
                        commit=commit, spec_t0=spec_t0, failed_cmds=failed_cmds,
                        structure_ok=structure_ok, review_ok=review_ok,
                        log_base=log_base,
                    )
                    return "passed"

            failure_history.append({"attempt": attempt, "report": failure_report})
            rec.update(status="failed", attempts=attempt, updated_at=_now())
            state.save()

            if stall_streak >= STALL_THRESHOLD_ATTEMPTS:
                reporter.spec_stalled(spec, attempt, stall_streak, log_base)
                _emit_spec_outcome(
                    status="failed", attempt=attempt, settings=settings,
                    commit=None, spec_t0=spec_t0, failed_cmds=failed_cmds,
                    structure_ok=structure_ok, review_ok=review_ok,
                    log_base=log_base, stalled=True,
                )
                return "failed"

        reporter.spec_failed(spec, settings.max_attempts, log_base)
        _emit_spec_outcome(
            status="failed", attempt=attempt, settings=settings,
            commit=None, spec_t0=spec_t0, failed_cmds=failed_cmds,
            structure_ok=structure_ok, review_ok=review_ok, log_base=log_base,
        )
        return "failed"
    finally:
        try:
            telemetry.finalize_spec_bundle(
                spec, rec, log_base, settings,
                gates=verify_cmds, stack=stack_name, review_panel=panel,
            )
        except Exception:
            pass
        try:
            telemetry.append_index(spec, rec, settings)
        except Exception:
            pass
        telemetry.clear_spec_context()


def _finish_feature_group(base_branch: str, branch: str, group_specs: list[Spec],
                          settings: Settings, reporter: Reporter) -> bool:
    """Best-effort docs pass once every spec in a feature group has passed,
    then merge the branch back into `base_branch` with a `--no-ff` merge
    commit: always append a CHANGELOG entry, make one best-effort attempt to
    update README.md, commit whatever changed, then merge.

    Merging back into `base_branch` is what lets features **stack**: every
    later feature is forked from `base_branch`, so once this one lands there
    the next builds on top of it. The `--no-ff` keeps the branch topology
    visible in the history graph.

    Returns whether the merge succeeded. A failed merge is fatal to the run:
    every later feature forks from `base_branch`, so continuing on an unmerged
    (or half-merged) base would silently drop this feature's work from the
    whole downstream stack.
    """
    log_base = settings.logs_root / "_features" / branch.replace("/", "_") / _now()
    update_changelog(settings.project_dir, group_specs)
    update_readme_best_effort(
        settings.project_dir, group_specs, settings.coding_model,
        settings.claude_bin, settings.driver,
        log_base / "readme.log", settings.agent_timeout,
        settings.debug, settings.terminal,
    )
    commit = git_commit(
        settings.project_dir, f"update docs for {branch}", group_specs[-1].id,
        settings.coding_model, settings.claude_bin, settings.driver,
        log_base / "docs-commit.log", settings.agent_timeout,
        settings.debug, settings.terminal,
        exclude_paths=_state_exclusions(settings),
    )
    reporter.feature_docs_updated(branch, commit)

    merged = merge_branch(
        settings.project_dir, base_branch, branch,
        message=f"Merge branch '{branch}' into {base_branch}",
    )
    if merged:
        reporter.feature_merged(branch, base_branch, merged)
        return True
    reporter.warn(
        f"could not merge {branch} into {base_branch} (conflict or git error). "
        f"Resolve it yourself:\n    git checkout {base_branch}\n"
        f"    git merge --no-ff {branch}"
    )
    return False


def run_specs(specs: list[Spec], state: State, settings: Settings,
              reporter: Reporter) -> int:
    """Run every spec in order; halt on the first failure. Returns an exit code."""
    base_gates = resolve_gates(settings)
    stack_name = resolve_profile(settings.project_dir, settings.stack).name

    # Feature-branch grouping: consecutive specs sharing a `branch` value run
    # on that branch, branched from the run's starting ("base") branch --
    # never from a previous feature's branch. A spec with no `branch` never
    # triggers a checkout, so branch-less runs behave exactly as before.
    use_branching = is_git_repo(settings.project_dir)
    base_branch = current_branch(settings.project_dir) if use_branching else None
    use_branching = use_branching and base_branch is not None
    active_branch: str | None = None
    group_specs: list[Spec] = []

    for i, spec in enumerate(specs):
        if state.is_passed(spec):
            reporter.spec_skipped(spec)
            continue

        if use_branching and spec.branch is not None and spec.branch != active_branch:
            # A failed checkout is fatal: carrying on would commit this spec's
            # work onto whatever branch happens to be checked out (usually the
            # base branch), silently bypassing the feature-branch workflow.
            err = (checkout_branch(settings.project_dir, base_branch)
                   or checkout_branch(settings.project_dir, spec.branch,
                                      base=base_branch))
            if err:
                reporter.warn(
                    f"could not switch to branch '{spec.branch}' for spec "
                    f"{spec.id}: {err}. Fix the branch (or the working tree) "
                    "and re-run to resume."
                )
                state.save()
                reporter.summary()
                reporter.run_halted(spec.id)
                return 1
            active_branch = spec.branch
            group_specs = []

        gates = spec.verify if spec.verify is not None else base_gates
        status = process_spec(spec, gates, state, settings, reporter, stack_name)
        if status != "passed":
            state.save()
            reporter.summary()
            reporter.run_halted(spec.id)
            return 1

        if use_branching and spec.branch is not None:
            group_specs.append(spec)
            next_spec = specs[i + 1] if i + 1 < len(specs) else None
            if next_spec is None or next_spec.branch != spec.branch:
                merged = _finish_feature_group(base_branch, spec.branch,
                                               group_specs, settings, reporter)
                if not merged:
                    state.save()
                    reporter.summary()
                    reporter.run_halted(f"merge of {spec.branch}")
                    return 1
                group_specs = []

    state.save()
    reporter.summary()
    reporter.run_passed()
    return 0
