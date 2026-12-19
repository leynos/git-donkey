"""INV-7: ``--record`` refreshes the record a run's own evidence attests.

A refresh is the one write ``git wheresat`` was given beyond retaining a boundary
no durable ref reaches, so it is measured rather than described. The invariant's
five cases are one test each: the anchor ref absent, present with an expectation
that matches, present with one that does not, present with none given, and a run
whose result was unresolved. Every one of them builds its own checkout, because
a record write is not a change a shared fixture could survive.

This module pins the cases that snapshot the run's whole output and read a record
whose evidence the branch has moved past, so their snapshots keep their names
beside the invariant. The other write paths, their refusals and the observations
they emit are in ``test_wheresat_record_writes.py``. The record is read back
through Git — the anchor ref with ``rev-parse``, the four values with
``config --list`` — rather than through the value the run reported, so the
evidence is the repository's state and not the command's account of it.
"""

from __future__ import annotations

import functools
import typing as typ

import pytest

from git_donkey import stack_records, wheresat
from tests.integration.wheresat_helpers import (
    CHILD,
    PARENT,
    Status,
    WheresatScenario,
    anchor,
    forget_record,
    reading,
    require_stream_snapshot,
    run_wheresat_in,
    stacked_child,
)
from tests.integration.wheresat_record_helpers import (
    RecordTrace,
    run_record,
    stored_record,
    traced,
)
from tests.output_assertions import require_line, require_stream, stream

if typ.TYPE_CHECKING:
    from pathlib import Path

    from syrupy.assertion import SnapshotAssertion

    from tests.observability_helpers import RecordingRecorder

pytestmark = [
    pytest.mark.timeout(120),
    pytest.mark.usefixtures("_fixed_commit_dates"),
]


_TRUNK: typ.Final = "main"
"""Branch the child's parent was grown a commit ahead of."""

_NOTHING_TO_RECORD: typ.Final = (
    "nothing was recorded: the run established no boundary to record"
)
"""Warning a ``--record`` run with no boundary to state prints."""

_UNATTESTED_TO_RECORD: typ.Final = (
    "nothing was recorded: the boundary rests on derived evidence, and only an "
    "attested claim is written back"
)
"""Warning a ``--record`` run whose boundary nobody declared prints."""


def _restack_the_child(scenario: WheresatScenario) -> None:
    """Replay the child's work onto the trunk, as a restack after a parent moves does.

    The record names the commit the child was cut at. Replaying the branch
    elsewhere leaves that commit off the branch's history, so the record's claim
    is still written down but no longer describes where the branch came from —
    which is the state the command has to read it as evidence for.
    """
    with scenario.repo() as repo:
        trunk = repo.heads[_TRUNK].commit.hexsha
    with scenario.worktree_repo() as child:
        child.git.rebase("--onto", trunk, scenario.boundary, CHILD)


def test_an_existing_anchor_is_not_replaced_without_an_expectation(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    snapshot: SnapshotAssertion,
) -> None:
    """INV-7, present with no expectation: the create-only half of the write.

    A record that is already anchored is replaced only by a run that names what
    the anchor holds. A run that names nothing is refused before anything is
    written, so an unqualified ``--record`` cannot quietly move a boundary that
    another run may already depend on.
    """
    scenario = stacked_child(tmp_path)
    before = reading(scenario)

    run = run_record(scenario, capsys)

    assert run.exit_code == Status.UNUSABLE, (
        f"expected the write to be refused, not exit {run.exit_code}"
    )
    require_stream(
        run.stderr,
        stream(
            "git-wheresat: an expected old object ID is required: the branch "
            f"'{CHILD}' already has a stack record whose anchor ref is "
            f"{scenario.boundary}; pass --expected-old with that commit to "
            "replace it"
        ),
        context="git wheresat stderr",
    )
    require_stream_snapshot(run, snapshot)
    assert not before.differences(reading(scenario)), (
        "a refused write changes nothing at all"
    )


def test_a_stale_expectation_is_refused_and_changes_nothing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    snapshot: SnapshotAssertion,
) -> None:
    """INV-7, present with a mismatched expectation: the write is refused.

    ``--expected-old`` is a compare-and-swap, so a run that names a commit the
    anchor does not hold is refused rather than allowed to replace a record that
    has moved on. The refusal names both commits, so the operator can see which
    of the two they were wrong about.
    """
    scenario = stacked_child(tmp_path)
    before = reading(scenario)

    run = run_record(scenario, capsys, expected=scenario.tip)

    assert run.exit_code == Status.UNUSABLE, (
        f"expected the stale expectation to be refused, not exit {run.exit_code}"
    )
    require_stream(
        run.stderr,
        stream(
            "git-wheresat: --expected-old does not match: the branch "
            f"'{CHILD}' holds {scenario.boundary}, not {scenario.tip}"
        ),
        context="git wheresat stderr",
    )
    require_stream_snapshot(run, snapshot)
    assert not before.differences(reading(scenario)), (
        "a refused write changes nothing at all"
    )


def test_an_unresolved_run_records_nothing_and_says_so(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    snapshot: SnapshotAssertion,
) -> None:
    """INV-7, an unresolved result: ``--record`` writes nothing and warns.

    The run below is refused because the boundary it would have to state names
    the branch's own tip, so there is no boundary to record. A run that wrote
    nothing and warned about nothing would leave a user who passed ``--record``
    believing the record moved.
    """
    scenario = stacked_child(tmp_path)
    before = reading(scenario)

    run = run_wheresat_in(
        scenario,
        wheresat.WheresatOptions(branch=PARENT, onto=PARENT, record=True),
        capsys,
        where="checkout",
    )

    assert run.exit_code == Status.REFUSED, (
        f"expected the refusal vector to be refused, not exit {run.exit_code}"
    )
    require_line(
        run.stdout,
        f"  - {_NOTHING_TO_RECORD}",
        context="git wheresat stdout",
    )
    require_stream_snapshot(run, snapshot)
    assert not before.differences(reading(scenario)), (
        "an unresolved run writes nothing, warning or not"
    )


def test_a_boundary_no_record_attests_is_not_written_back(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    recording_recorder: RecordingRecorder,
    snapshot: SnapshotAssertion,
) -> None:
    """Only a claim is written back: a computed boundary stays a computation.

    With both artefacts of the child's record gone, whatever the run establishes
    rests on where the branch forked from the trunk — real evidence about where
    the branch came from, but nobody's declaration. Promoting it into a record
    would make the next run read a computation as a claim, which is INV-7's
    point.
    """
    scenario = stacked_child(tmp_path)
    forget_record(scenario)
    before = reading(scenario)

    run, trace = traced(
        recording_recorder, functools.partial(run_record, scenario, capsys)
    )

    assert run.exit_code == Status.ESTABLISHED, (
        f"expected the surviving history to establish the boundary, not exit "
        f"{run.exit_code}: {run.stdout.strip()}"
    )
    require_line(
        run.stdout,
        f"  - {_UNATTESTED_TO_RECORD}",
        context="git wheresat stdout",
    )
    require_stream_snapshot(run, snapshot)
    assert trace == RecordTrace(outcomes=("rejected",), error_kinds=(), timed=False), (
        "the write is observed as rejected rather than skipped, and having "
        f"nothing to write is not a failure of writing: {trace}"
    )
    assert anchor(scenario) is None, "and no record is invented for the branch"
    assert not before.differences(reading(scenario)), "and nothing was written"


def test_a_record_the_branch_has_moved_past_is_not_written_back(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    recording_recorder: RecordingRecorder,
    snapshot: SnapshotAssertion,
) -> None:
    """A record the branch has moved past is evidence, not a claim to restate.

    This is what makes a birth record go stale. Once the parent has been
    integrated and the branch restacked onto it, the tip the record was written
    from is no longer on the branch, so the record stops saying where the branch
    came from and becomes one more thing the run knows. The run still answers
    with the boundary the surviving history agrees on and still writes nothing
    back, because only an attested claim may become a record.
    """
    scenario = stacked_child(tmp_path)
    _restack_the_child(scenario)
    before = reading(scenario)
    superseded = stored_record(scenario)

    assert superseded.recorded_from == scenario.boundary, (
        "the record still names the tip it was written from, which the restack "
        "left behind: it is the record's age, not its absence, that the run reads"
    )
    assert superseded.evidence == stack_records.EVIDENCE_BIRTH, (
        "and it is still the birth record, so nothing here refreshed it first"
    )

    run, trace = traced(
        recording_recorder, functools.partial(run_record, scenario, capsys)
    )

    assert run.exit_code == Status.ESTABLISHED, (
        f"expected the restacked branch's history to establish a boundary, not "
        f"exit {run.exit_code}: {run.stdout.strip()}"
    )
    require_line(
        run.stdout,
        f"  - {_UNATTESTED_TO_RECORD}",
        context="git wheresat stdout",
    )
    require_stream_snapshot(run, snapshot)
    assert trace == RecordTrace(outcomes=("rejected",), error_kinds=(), timed=False), (
        "the write is observed as rejected rather than skipped, and having "
        f"nothing to write is not a failure of writing: {trace}"
    )
    assert anchor(scenario) == scenario.boundary, (
        "the anchor still names the boundary the record attests, unmoved"
    )
    assert not before.differences(reading(scenario)), "and nothing was written"
