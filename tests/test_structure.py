"""Unit tests for `harness_core.structure` -- the file-structure gate.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from harness_core.config import Settings
from harness_core.driver import ClaudeDriver
from harness_core.specs import Spec
from harness_core.structure import (
    FilesSection,
    StructureReport,
    build_structure_prompt,
    compare,
    has_enforceable_structure,
    parse_files_section,
    review_structure,
)
from harness_core import telemetry

# The exact example tree shipped in specs/TEMPLATE.md.
TEMPLATE_TREE = """\
src/
├── lib/
│   ├── schedule.ts                 -- MODIFY   add the recurring-event branch
│   ├── time.ts                     -- READ     formatTime(); already in the repo
│   └── ics/
│       ├── builder.ts              -- ADD      new .ics builder
│       └── builder.test.ts         -- ADD      golden-file cases
└── app/
    └── api/
        └── generate/
            └── route.ts            -- MODIFY   call the new builder"""


def _body_with_files(tree: str, heading: str = "## Files (technical — enforced by the structure gate)") -> str:
    return (
        "## Goal\n\ndo the thing\n\n"
        f"{heading}\n\nsome prose\n\n"
        f"```text\n{tree}\n```\n\n"
        "## Implementation Notes\n\nnotes here\n"
    )


_FULL_BODY = """\
## Goal (functional)

GOAL_MARKER text.

## Acceptance Criteria (functional)

- [ ] AC_MARKER one.

## Files (technical — enforced by the structure gate)

```text
src/
└── a.ts        -- MODIFY   FILES_MARKER
```

## Implementation Notes (technical — advisory)

IMPL_MARKER details.
"""


class BuildStructurePromptTests(unittest.TestCase):
    def test_prompt_includes_goal_and_files_but_excludes_criteria_and_notes(self):
        spec = Spec(id="S-1", title="t", verify=None, body=_FULL_BODY,
                    path=Path("/tmp/S-1.md"), content_hash="h")
        prompt = build_structure_prompt(spec, StructureReport())

        self.assertIn("GOAL_MARKER", prompt)
        self.assertIn("FILES_MARKER", prompt)
        self.assertNotIn("AC_MARKER", prompt)
        self.assertNotIn("IMPL_MARKER", prompt)

    def test_missing_files_heading_falls_back_to_full_body(self):
        body = "## Goal\n\nGOAL_MARKER.\n\n## Implementation Notes\n\nIMPL_MARKER.\n"
        spec = Spec(id="S-1", title="t", verify=None, body=body,
                    path=Path("/tmp/S-1.md"), content_hash="h")
        prompt = build_structure_prompt(spec, StructureReport())

        self.assertIn("GOAL_MARKER", prompt)
        self.assertIn("IMPL_MARKER", prompt)


class ParseFilesSectionTests(unittest.TestCase):
    def test_reconstructs_full_paths_and_tags_from_the_template_tree(self):
        section = parse_files_section(_body_with_files(TEMPLATE_TREE))
        self.assertIsNotNone(section)
        self.assertEqual(
            section.tagged,
            [
                ("src/lib/schedule.ts", "MODIFY"),
                ("src/lib/ics/builder.ts", "ADD"),
                ("src/lib/ics/builder.test.ts", "ADD"),
                ("src/app/api/generate/route.ts", "MODIFY"),
            ],
        )

    def test_all_paths_holds_every_file_but_no_directories(self):
        section = parse_files_section(_body_with_files(TEMPLATE_TREE))
        self.assertEqual(
            section.all_paths,
            {
                "src/lib/schedule.ts",
                "src/lib/time.ts",  # a -- READ context file: known, not tagged
                "src/lib/ics/builder.ts",
                "src/lib/ics/builder.test.ts",
                "src/app/api/generate/route.ts",
            },
        )
        # Directories (lib/, ics/, app/, ...) are not files and must not appear.
        self.assertNotIn("src/lib", section.all_paths)
        self.assertNotIn("src", section.all_paths)

    def test_untagged_context_files_are_known_but_not_tagged(self):
        tree = (
            "src/\n"
            "├── lib/\n"
            "│   ├── a.ts        -- MODIFY\n"
            "│   └── b.ts        -- ADD\n"
            "└── config.ts\n"
        )
        section = parse_files_section(_body_with_files(tree))
        self.assertEqual(section.tagged,
                         [("src/lib/a.ts", "MODIFY"), ("src/lib/b.ts", "ADD")])
        # The untagged context file is tracked so a later change to it is not
        # mistaken for an undeclared surprise.
        self.assertIn("src/config.ts", section.all_paths)

    def test_read_tag_is_context_not_enforced(self):
        tree = (
            "src/\n"
            "├── a.ts        -- MODIFY   the change\n"
            "└── dep.ts      -- READ     imported; from S-003\n"
        )
        section = parse_files_section(_body_with_files(tree))
        # READ never joins the enforced set...
        self.assertEqual(section.tagged, [("src/a.ts", "MODIFY")])
        # ...but is still known, so touching it isn't an undeclared surprise,
        # and its path is clean (the "from S-003" comment is not baked in).
        self.assertIn("src/dep.ts", section.all_paths)

    def test_hash_comment_is_stripped_from_the_path(self):
        # Regression: an untagged context line's `#` comment used to be folded
        # into the reconstructed path, corrupting `all_paths`.
        tree = (
            "src/\n"
            "├── a.ts        -- MODIFY\n"
            "└── client.ts   # from S-015B — Prisma client; import\n"
        )
        section = parse_files_section(_body_with_files(tree))
        self.assertIn("src/client.ts", section.all_paths)
        self.assertNotIn(
            "src/client.ts   # from S-015B — Prisma client; import",
            section.all_paths,
        )

    def test_read_and_context_files_are_not_undeclared_when_changed(self):
        tree = (
            "src/\n"
            "├── a.ts        -- MODIFY\n"
            "└── dep.ts      -- READ     from S-003\n"
        )
        section = parse_files_section(_body_with_files(tree))
        report = compare(section, {"src/a.ts": "M", "src/dep.ts": "M"})
        self.assertTrue(report.clean)
        self.assertEqual(report.undeclared, [])

    def test_full_line_comment_inside_the_fence_is_not_a_file(self):
        tree = (
            "src/\n"
            "# these are all pre-existing — do NOT recreate:\n"
            "└── a.ts        -- MODIFY\n"
        )
        section = parse_files_section(_body_with_files(tree))
        self.assertEqual(section.tagged, [("src/a.ts", "MODIFY")])
        self.assertEqual(section.all_paths, {"src/a.ts"})

    def test_returns_none_without_a_files_section(self):
        self.assertIsNone(parse_files_section("## Goal\n\nno files section here\n"))

    def test_returns_none_when_section_has_no_fenced_block(self):
        body = "## Files\n\njust prose, no tree fence\n\n## Next\n"
        self.assertIsNone(parse_files_section(body))

    def test_matches_the_old_advisory_heading_too(self):
        # Back-compat: specs written before the rename still parse.
        section = parse_files_section(
            _body_with_files(TEMPLATE_TREE, heading="## Files (technical — advisory)"))
        self.assertIsNotNone(section)
        self.assertEqual(len(section.tagged), 4)

    def test_has_enforceable_structure(self):
        self.assertTrue(has_enforceable_structure(_body_with_files(TEMPLATE_TREE)))
        self.assertFalse(has_enforceable_structure("## Goal\n\nnothing\n"))
        # A section with a tree but no change tags is not enforceable.
        self.assertFalse(has_enforceable_structure(
            _body_with_files("src/\n└── a.ts\n")))


class CompareTests(unittest.TestCase):
    def _section(self) -> FilesSection:
        tree = (
            "src/\n"
            "├── lib/\n"
            "│   ├── a.ts        -- MODIFY\n"
            "│   └── b.ts        -- ADD\n"
            "└── config.ts\n"
        )
        return parse_files_section(_body_with_files(tree))

    def test_clean_when_every_tag_is_satisfied_and_nothing_undeclared(self):
        report = compare(self._section(),
                         {"src/lib/a.ts": "M", "src/lib/b.ts": "A"})
        self.assertTrue(report.clean)
        self.assertEqual(len(report.satisfied), 2)
        self.assertEqual(report.unmet, [])
        self.assertEqual(report.undeclared, [])

    def test_untouched_declared_file_is_unmet(self):
        report = compare(self._section(), {"src/lib/a.ts": "M"})
        self.assertFalse(report.clean)
        self.assertIn(("src/lib/b.ts", "ADD", "untouched"), report.unmet)

    def test_wrong_status_for_a_tag_is_unmet(self):
        # a.ts was tagged MODIFY but shows up as a brand-new add.
        report = compare(self._section(),
                         {"src/lib/a.ts": "A", "src/lib/b.ts": "A"})
        self.assertFalse(report.clean)
        self.assertIn(("src/lib/a.ts", "MODIFY", "A"), report.unmet)

    def test_untagged_context_file_change_is_not_undeclared(self):
        report = compare(self._section(),
                         {"src/lib/a.ts": "M", "src/lib/b.ts": "A",
                          "src/config.ts": "M"})
        self.assertTrue(report.clean)
        self.assertEqual(report.undeclared, [])

    def test_a_file_outside_the_plan_is_flagged_undeclared(self):
        report = compare(self._section(),
                         {"src/lib/a.ts": "M", "src/lib/b.ts": "A",
                          "src/sneaky.ts": "A"})
        self.assertFalse(report.clean)
        self.assertIn(("src/sneaky.ts", "A"), report.undeclared)


class ReviewStructureTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.log_path = Path(self._tmpdir.name) / "attempt-1.structure.log"
        self.body = _body_with_files(
            "src/\n"
            "├── a.ts        -- MODIFY\n"
            "└── b.ts        -- ADD\n"
        )

    def _spec(self, body: str) -> Spec:
        return Spec(id="S-1", title="t", verify=None, body=body,
                    path=Path("/tmp/S-1.md"), content_hash="h")

    def _run(self, changeset, agent_verdict=None):
        """Run review_structure with a fake changeset and (optionally) a fake
        agent verdict; returns (result, run_capped_mock)."""
        def fake_run_capped(cmd, **kwargs):
            raw = json.dumps({"result": agent_verdict[1], "is_error": not agent_verdict[0]})
            return 0, raw, "", False

        with patch("harness_core.structure.changed_paths", return_value=changeset), \
             patch("harness_core.agent.run_capped",
                   side_effect=fake_run_capped) as capped:
            result = review_structure(
                self._spec(self.body), Path("/tmp/project"), "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path,
            )
        return result, capped

    def test_no_files_section_passes_without_touching_git_or_agent(self):
        changed = MagicMock()
        with patch("harness_core.structure.changed_paths", changed), \
             patch("harness_core.agent.run_capped") as capped:
            ok, feedback, verdict = review_structure(
                self._spec("## Goal\n\nno files here\n"), Path("/tmp/project"),
                "claude-opus-4-8", "claude", ClaudeDriver(),
                self.log_path,
            )
        self.assertTrue(ok)
        self.assertIsNone(feedback)
        self.assertTrue(verdict)
        changed.assert_not_called()  # never even diffed
        capped.assert_not_called()   # never spent an agent

    def test_clean_changeset_passes_deterministically_without_an_agent(self):
        (ok, feedback, verdict), capped = self._run({"src/a.ts": "M", "src/b.ts": "A"})
        self.assertTrue(ok)
        self.assertIsNone(feedback)
        self.assertTrue(verdict)
        capped.assert_not_called()  # free pass -- the diff already matched

    def test_discrepancy_then_agent_pass(self):
        (ok, feedback, verdict), capped = self._run(
            {"src/a.ts": "M", "src/b.ts": "A", "extra.ts": "A"},
            agent_verdict=(True, "the extra file is a benign helper\nVERDICT: PASS"),
        )
        self.assertTrue(ok)
        self.assertIsNone(feedback)
        self.assertTrue(verdict)
        capped.assert_called_once()  # the agent was consulted

    def test_discrepancy_then_agent_fail_returns_evidence_and_findings(self):
        (ok, feedback, verdict), _ = self._run(
            {"src/a.ts": "A", "dup/a.ts": "A"},  # a.ts duplicated, not modified
            agent_verdict=(True, "a.ts was duplicated under dup/\nVERDICT: FAIL"),
        )
        self.assertFalse(ok)
        self.assertFalse(verdict)
        # Deterministic evidence is included for the coder...
        self.assertIn("src/a.ts", feedback)
        self.assertIn("src/b.ts", feedback)  # untouched ADD target
        # ...alongside the agent's findings.
        self.assertIn("duplicated", feedback)

    def test_agent_without_a_verdict_line_is_treated_as_not_followed(self):
        (ok, feedback, verdict), _ = self._run(
            {"extra.ts": "A", "src/a.ts": "M", "src/b.ts": "A"},
            agent_verdict=(True, "hmm, I am not sure and forgot to vote"),
        )
        self.assertFalse(ok)
        self.assertIsNone(verdict)
        self.assertIn("did not emit a clear VERDICT", feedback)

    def test_errored_agent_also_carries_a_none_verdict(self):
        # An agent that errors out leaves no VERDICT line either, so it
        # collapses into the same "no usable verdict" state as an ambiguous
        # response -- the caller cannot tell a broken output channel from a
        # reviewer that simply forgot to vote, and shouldn't have to.
        (ok, feedback, verdict), _ = self._run(
            {"extra.ts": "A", "src/a.ts": "M", "src/b.ts": "A"},
            agent_verdict=(False, "boom, the reviewer agent crashed"),
        )
        self.assertFalse(ok)
        self.assertIsNone(verdict)
        self.assertIn("reviewer agent itself errored", feedback)

    def test_debug_mode_uses_interactive_path_not_headless(self):
        """With debug=True the structure reviewer calls run_attached, not run_capped."""
        with patch("harness_core.structure.changed_paths",
                   return_value={"src/a.ts": "M", "extra.ts": "A"}), \
             patch("harness_core.agent.run_capped") as capped, \
             patch("harness_core.agent.run_attached", return_value=0) as attached:
            review_structure(
                self._spec(self.body), Path("/tmp/project"), "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path,
                debug=True, terminal="test-terminal",
            )
        capped.assert_not_called()
        attached.assert_called_once()


class StructureDebugConfirmPromptTests(unittest.TestCase):
    """Spec S-012: the structure gate honours the same opt-in debug-confirm
    prompt as the acceptance reviewer."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.log_path = Path(self._tmpdir.name) / "attempt-1.structure.log"
        self.log_path.write_text("", encoding="utf-8")
        self.body = _body_with_files(
            "src/\n"
            "├── a.ts        -- MODIFY\n"
            "└── b.ts        -- ADD\n"
        )
        self.spec = Spec(id="S-9", title="t", verify=None, body=self.body,
                         path=Path("/tmp/S-9.md"), content_hash="h")
        self.changeset = {"extra.ts": "A", "src/a.ts": "M", "src/b.ts": "A"}

    def _run(self, result_text="hmm, forgot to vote", debug=True, debug_confirm=True):
        with patch("harness_core.structure.changed_paths", return_value=self.changeset), \
             patch("harness_core.structure.invoke_agent",
                   return_value=(True, result_text)):
            return review_structure(
                self.spec, Path("/tmp/project"), "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path,
                debug=debug, debug_confirm=debug_confirm,
            )

    def test_setting_off_never_prompts_and_stays_not_followed(self):
        with patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input") as mock_input:
            ok, _, verdict = self._run(debug_confirm=False)
        mock_input.assert_not_called()
        self.assertFalse(ok)
        self.assertIsNone(verdict)

    def test_stdin_not_a_tty_never_prompts(self):
        with patch("sys.stdin.isatty", return_value=False), \
             patch("builtins.input") as mock_input:
            ok, _, _ = self._run(debug_confirm=True)
        mock_input.assert_not_called()
        self.assertFalse(ok)

    def test_yes_answer_turns_a_missing_verdict_into_followed(self):
        with patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input", return_value="y"):
            ok, feedback, _ = self._run()
        self.assertTrue(ok)
        self.assertIsNone(feedback)
        self.assertIn("developer confirmed PASS", self.log_path.read_text())

    def test_no_answer_leaves_it_not_followed(self):
        with patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input", return_value="n"):
            ok, feedback, _ = self._run()
        self.assertFalse(ok)
        self.assertIn("developer confirmed FAIL", feedback)

    def test_unrecognised_input_reprompts_instead_of_passing(self):
        with patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input", side_effect=["nope", "?", "y"]) as mock_input:
            ok, _, _ = self._run()
        self.assertTrue(ok)
        self.assertEqual(mock_input.call_count, 3)

    def test_end_of_input_counts_as_not_met(self):
        with patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input", side_effect=EOFError):
            ok, _, verdict = self._run()
        self.assertFalse(ok)
        self.assertIsNone(verdict)

    def test_explicit_fail_is_never_prompted(self):
        with patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input") as mock_input:
            ok, _, _ = self._run(result_text="bad\nVERDICT: FAIL")
        mock_input.assert_not_called()
        self.assertFalse(ok)

    def test_prompt_names_the_spec_and_the_structure_reviewer(self):
        captured = {}

        def fake_input(prompt):
            captured["prompt"] = prompt
            return "y"

        with patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input", side_effect=fake_input):
            self._run()
        self.assertIn(self.spec.id, captured["prompt"])
        self.assertIn("structure reviewer", captured["prompt"])


class InvokeAgentStageTests(unittest.TestCase):
    """Spec S-005: the structure reviewer's invoke_agent call is tagged with
    stage="structure" for telemetry."""

    def test_passes_stage_structure(self):
        body = _body_with_files(
            "src/\n"
            "├── a.ts        -- MODIFY\n"
            "└── b.ts        -- ADD\n"
        )
        spec = Spec(id="S-1", title="t", verify=None, body=body,
                    path=Path("/tmp/S-1.md"), content_hash="h")
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "structure.log"
            mock_invoke = MagicMock(return_value=(True, "VERDICT: PASS"))
            with patch("harness_core.structure.changed_paths", return_value={}), \
                 patch("harness_core.structure.invoke_agent", mock_invoke):
                review_structure(spec, Path("/tmp/project"), "claude-opus-4-8",
                                 "claude", ClaudeDriver(), log_path)

            self.assertEqual(mock_invoke.call_args.kwargs["stage"], "structure")


def _telemetry_settings(project_dir: Path, telemetry_dir: Path) -> Settings:
    return Settings(
        specs=Path("/tmp/specs"),
        project_dir=project_dir,
        state_dir=project_dir / ".harness",
        logs_root=project_dir / ".harness" / "logs",
        model="review-model",
        coding_model="coding-model",
        review_enabled=True,
        review_panel=1,
        structure_gate_enabled=True,
        max_attempts=1,
        driver=ClaudeDriver(),
        claude_bin="claude",
        package_manager="auto",
        stack="auto",
        min_coverage=0,
        verify_override=None,
        max_failure_chars=8000,
        agent_timeout=60,
        gate_timeout=60,
        debug=False,
        terminal="x-terminal-emulator",
        debug_confirm=False,
        telemetry_dir=telemetry_dir,
    )


class StructureVerdictTelemetryTests(unittest.TestCase):
    """Spec S-007: `review_structure` emits exactly one `verdict` event, and
    none at all when there is nothing enforceable to check."""

    def setUp(self):
        telemetry.reset_for_tests()
        self.addCleanup(telemetry.reset_for_tests)
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.project_dir = Path(self._tmpdir.name) / "project"
        self.project_dir.mkdir()
        self.telemetry_dir = Path(self._tmpdir.name) / "telemetry"
        self.log_path = self.project_dir / "attempt-1.structure.log"
        self.body = _body_with_files(
            "src/\n"
            "├── a.ts        -- MODIFY\n"
            "└── b.ts        -- ADD\n"
        )

    def _spec(self, body: str) -> Spec:
        return Spec(id="S-1", title="t", verify=None, body=body,
                    path=Path("/tmp/S-1.md"), content_hash="h")

    def _events(self) -> list[dict]:
        run_id = telemetry.current_run_id()
        slug = telemetry.project_slug(self.project_dir)
        path = self.telemetry_dir / slug / "_runs" / run_id / "events.jsonl"
        if not path.is_file():
            return []
        events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        return [e for e in events if e["event_type"] == "verdict"]

    def _begin_run(self) -> None:
        telemetry.begin_run(_telemetry_settings(self.project_dir, self.telemetry_dir))

    def test_deterministic_clean_emits_one_event_with_agent_not_invoked(self):
        self._begin_run()
        with patch("harness_core.structure.changed_paths",
                   return_value={"src/a.ts": "M", "src/b.ts": "A"}), \
             patch("harness_core.agent.run_capped") as capped:
            review_structure(
                self._spec(self.body), self.project_dir, "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path,
            )
        capped.assert_not_called()

        events = self._events()
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["reviewer_kind"], "structure")
        self.assertIsNone(event["lens"])
        self.assertEqual(event["panel_index"], 1)
        self.assertEqual(event["panel_size"], 1)
        self.assertFalse(event["agent_invoked"])
        self.assertTrue(event["passed"])
        self.assertTrue(event["raw_verdict"])
        self.assertFalse(event["debug_confirmed"])
        self.assertEqual(event["feedback_chars"], 0)
        self.assertIsNone(event["log_path"])

    def test_no_tagged_files_emits_no_verdict_event(self):
        self._begin_run()
        with patch("harness_core.structure.changed_paths") as changed, \
             patch("harness_core.agent.run_capped") as capped:
            review_structure(
                self._spec("## Goal\n\nno files here\n"), self.project_dir,
                "claude-opus-4-8", "claude", ClaudeDriver(), self.log_path,
            )
        changed.assert_not_called()
        capped.assert_not_called()
        self.assertEqual(self._events(), [])

    def test_agent_path_emits_one_event_with_agent_invoked(self):
        self._begin_run()

        def fake_run_capped(cmd, **kwargs):
            raw = json.dumps({"result": "extra file is benign\nVERDICT: PASS",
                              "is_error": False})
            return 0, raw, "", False

        with patch("harness_core.structure.changed_paths",
                   return_value={"src/a.ts": "M", "src/b.ts": "A", "extra.ts": "A"}), \
             patch("harness_core.agent.run_capped", side_effect=fake_run_capped):
            review_structure(
                self._spec(self.body), self.project_dir, "claude-opus-4-8",
                "claude", ClaudeDriver(), self.log_path,
            )

        events = self._events()
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertTrue(event["agent_invoked"])
        self.assertTrue(event["passed"])
        self.assertTrue(event["raw_verdict"])
        self.assertTrue(event["agent_ok"])
        self.assertEqual(event["log_path"], str(self.log_path.resolve()))


if __name__ == "__main__":
    unittest.main()
