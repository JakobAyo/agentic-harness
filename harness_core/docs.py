"""Feature-completion docs: append a CHANGELOG entry and make one best-effort
attempt to bring README.md up to date once every spec in a feature group has
passed."""

from __future__ import annotations

import re
from pathlib import Path

from .agent import invoke_agent
from .config import DEFAULT_AGENT_TIMEOUT
from .specs import Spec

_UNRELEASED_HEADING = "## [Unreleased]"
_VERSION_HEADING_RE = re.compile(r"^## \[\d", re.MULTILINE)


def update_changelog(project_dir: Path, specs: list[Spec]) -> None:
    """Append a bullet per spec to an `## [Unreleased]` `### Added` section,
    creating that section above the most recent dated version if needed.

    Deterministic Python templating (no agent call) so this step is always
    testable and never skipped, unlike the best-effort README update.
    """
    path = project_dir / "CHANGELOG.md"
    if not path.exists():
        return
    text = path.read_text(encoding="utf-8")
    bullets = "\n".join(f"- {t.id}: {t.title}" for t in specs)

    if _UNRELEASED_HEADING in text:
        start = text.index(_UNRELEASED_HEADING) + len(_UNRELEASED_HEADING)
        next_version = _VERSION_HEADING_RE.search(text, start)
        end = next_version.start() if next_version else len(text)
        section = text[start:end]
        if "### Added" in section:
            added_at = start + section.index("### Added") + len("### Added")
            text = text[:added_at] + "\n" + bullets + text[added_at:]
        else:
            insertion = "\n\n### Added\n" + bullets + "\n"
            text = text[:end].rstrip("\n") + insertion + "\n" + text[end:]
    else:
        block = f"{_UNRELEASED_HEADING}\n\n### Added\n{bullets}\n\n"
        match = _VERSION_HEADING_RE.search(text)
        if match:
            text = text[:match.start()] + block + text[match.start():]
        else:
            text = text.rstrip("\n") + "\n\n" + block
    path.write_text(text, encoding="utf-8")


def update_readme_best_effort(project_dir: Path, specs: list[Spec],
                              coding_model: str, bin: str, driver,
                              log_path: Path,
                              timeout: int = DEFAULT_AGENT_TIMEOUT,
                              debug: bool = False,
                              terminal: str | None = None) -> None:
    """One best-effort agent attempt to bring README.md up to date.

    Deciding whether a feature is documentation-relevant needs judgment, so
    this is delegated to a coding agent (like `git_commit` delegates staging
    decisions) rather than done with Python string surgery. A no-op (nothing
    README-relevant changed) is a normal outcome, not a failure.
    """
    spec_list = "\n".join(f"- {t.id}: {t.title}" for t in specs)
    prompt = (
        "You are an automated coding agent working inside an existing "
        "software project. A feature made up of the following completed "
        "specs was just finished on its feature branch:\n\n"
        f"{spec_list}\n\n"
        "Make a best-effort update to README.md ONLY if this feature added "
        "something documentation-relevant (e.g. a new flag, module, command, "
        "or user-visible behavior worth documenting). If nothing "
        "README-relevant changed, leave README.md untouched -- that is the "
        "expected outcome for most features, not an error.\n\n"
        "## Rules\n"
        "- Change only README.md, and only if there is something worth "
        "documenting.\n"
        "- Do NOT run git commands; the harness handles commits."
    )
    invoke_agent(prompt, project_dir, coding_model, access="write",
                bin=bin, driver=driver, log_path=log_path, timeout=timeout,
                debug=debug, terminal=terminal, stage="readme")
