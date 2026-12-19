"""The warnings a ``git wheresat`` report raises when a replay cannot run.

A report can be correct about the boundary and still be unsafe to act on: a
rebase may already be in progress in the worktree, files may be uncommitted, or
the worktree may not be readable at all. The warning is owed on every verdict
— a refusal is as replayable-looking as an established boundary to a reader
skimming for the commands — so it cannot belong to one section, and these tests
pin that it is added under the headline and changes nothing else.

Two claims matter as much as the warnings themselves: that a clean, idle
worktree warns about nothing, so the absence of a warning means something, and
that two obstacles are two lines, each naming what the reader must repair. An
unreadable worktree is warned about rather than dropped, because silence would
read as a clean worktree, which is a claim the run cannot make.

The cases live in the shared corpus, ``test_wheresat_report``; the text
snapshots, the envelope, and the pasteable plan are pinned in their own
modules.
"""

from __future__ import annotations

import typing as typ

import pytest

from git_donkey import wheresat_report as report
from git_donkey.wheresat_records import GitOperation, WorktreeState
from git_donkey.wheresat_run_policy import (
    unknown_worktree_warning,
    worktree_warnings,
)
from tests.unit.test_wheresat_report import (
    _CASES,
    _OBSTACLES,
    _established,
    assessment_of,
)

if typ.TYPE_CHECKING:
    from syrupy.assertion import SnapshotAssertion


def test_the_warnings_a_replay_cannot_run_under_match_snapshot(
    snapshot: SnapshotAssertion,
) -> None:
    """The prose that stops a reader running an unsafe replay must not drift."""
    assessment, request = _established()
    warnings = worktree_warnings(
        request.branch,
        WorktreeState(operation=GitOperation.REBASE, dirty=True),
    )
    rendered = report.render_text(assessment, request, warnings=warnings)
    lines = report._text_warnings(warnings)

    assert lines[1] == "Warnings", "the warned report has a warnings section"
    assert lines[2].startswith("  - a rebase is already in progress"), (
        "the stopped operation is named in the report"
    )
    assert lines[3].startswith(
        "  - the worktree holding child has uncommitted changes"
    ), "the dirty worktree is named in the report"
    assert rendered == snapshot, (
        "expected the warned report to match the recorded snapshot"
    )


def test_the_envelope_carries_the_warnings_match_snapshot(
    snapshot: SnapshotAssertion,
) -> None:
    """A script reading the envelope should read the warnings there too."""
    assessment, request = _established()
    warnings = unknown_worktree_warning("child", "fatal: no such worktree")
    rendered = report.render_json(assessment, request, warnings=warnings)
    assert rendered == snapshot, (
        "expected the warned envelope to match the recorded snapshot"
    )


def test_a_warning_is_added_under_the_headline_and_changes_nothing_else() -> None:
    """The warning is owed on every verdict, so it cannot belong to one section."""
    assessment, request = _established()
    warnings = ("a rebase is already in progress in the worktree holding child",)
    plain = report.render_text(assessment, request)
    warned = report.render_text(assessment, request, warnings=warnings)
    section = "\n".join(report._text_warnings(warnings)) + "\n"

    assert "Warnings" in warned, "the section is rendered"
    assert warned.replace(section, "", 1) == plain, (
        "expected a warning to add its section and change nothing else"
    )


@pytest.mark.parametrize("name", tuple(_CASES))
def test_every_verdict_renders_a_warning_it_is_given(name: str) -> None:
    """A run that cannot replay must say so whatever it made of the boundary."""
    case = _CASES[name]()
    warnings = worktree_warnings(
        case.request.branch, WorktreeState(operation=None, dirty=True)
    )
    rendered = report.render_text(assessment_of(case), case.request, warnings=warnings)

    assert "Warnings" in rendered, "the warning is rendered on this verdict too"


def test_a_clean_idle_worktree_warns_about_nothing() -> None:
    """A run with nothing to warn about prints no section and emits no prose."""
    assert not worktree_warnings("child", WorktreeState(operation=None, dirty=False)), (
        "a worktree at rest raises no warning"
    )


def test_a_stopped_rebase_and_dirty_files_are_warned_about_separately() -> None:
    """Two obstacles are two lines, each naming what the reader must repair."""
    warnings = worktree_warnings(
        "child", WorktreeState(operation=GitOperation.CHERRY_PICK, dirty=True)
    )

    assert len(warnings) == _OBSTACLES, "each obstacle is reported in its own right"
    assert "cherry-pick" in warnings[0], "the operation is named"
    assert "uncommitted changes" in warnings[1], "the changes are named"
    assert all("child" in warning for warning in warnings), (
        "each warning names the branch it is about"
    )


def test_an_unreadable_worktree_is_warned_about_rather_than_dropped(
    snapshot: SnapshotAssertion,
) -> None:
    """Silence would read as a clean worktree, which is a claim the run cannot make."""
    (warning,) = unknown_worktree_warning("child", "fatal: bad object")

    assert warning == snapshot, (
        "the warning says the answer is missing, carries what Git reported, and "
        "names the branch it is about"
    )
