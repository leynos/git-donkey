"""Unit tests for the record lifecycle a completed sweep leaves behind.

A ``git-plonk`` cleanup run makes three writes around every branch it finishes
with: it preserves the branch's tip as a tombstone, deletes the branch, and
clears the live record the tombstone replaces. These tests pin what those
writes owe each other — a branch is never deleted without its tombstone, a
refusal leaves the record beside the branch, and a clear the store refuses is
reported rather than fatal.

The record housekeeping the sweep performs beside those writes is in
``test_plonk_record_sweep.py``. The workflow's own examples live in
``test_plonk_cleanup.py``, the batch rules they generalise in
``test_plonk_cleanup_properties.py``, and the doubles and builders all three
share in ``plonk_cleanup_helpers``.
"""

from __future__ import annotations

import typing as typ

from git_donkey import plonk, stack_record_git
from tests.output_assertions import require_stream, stream
from tests.unit.plonk_cleanup_helpers import (
    RECORDED_TIP,
    WORKTREE_BRANCH,
    AdapterBehaviour,
    EntombFirstAdapter,
    RecordingGitAdapter,
    RecordingStackStore,
    candidate,
    cleanup_surfaces,
    marker_for,
    run_cleanup,
)

if typ.TYPE_CHECKING:
    import pytest

    from tests.observability_helpers import RecordingRecorder

_FORGOTTEN_BRANCH = "issue-124-forgotten"
"""Branch whose tombstone the store refuses to write."""

_ALREADY_ENTOMBED = "issue-100-already-entombed"
"""Branch whose tombstone the store already holds, so the guard cannot pass."""

_UNSAFE_BRANCH = "issue-125-release.lock"
"""Completed branch whose name the record store refuses in a ref path.

The name follows the issue convention, so the run selects it, and ends in a
component Git reserves for its own lock files, which is the shape
``stack_record_git.validate_ref_component`` refuses with ``ValueError``.
"""


def test_a_supplied_behaviour_is_merged_with_the_named_refusals() -> None:
    """A caller may name refusals and supply a behaviour, and the two combine.

    ``AdapterBehaviour`` already carries ``deletion_failures``, so a helper
    that passed the keyword beside ``asdict(behaviour)`` would be the same
    keyword twice and raise ``TypeError``. The two sources mean the union of
    the branches refused, which is what a test that wants extra behaviour and
    an extra refusal together expects.
    """
    elsewhere = marker_for(candidate(WORKTREE_BRANCH, 123))
    adapter = EntombFirstAdapter(
        [elsewhere],
        RecordingStackStore(),
        deletion_failures=["named-branch"],
        behaviour=AdapterBehaviour(deletion_failures=frozenset({"from-behaviour"})),
    )

    assert adapter.behaviour.deletion_failures == frozenset({
        "named-branch",
        "from-behaviour",
    }), "the named refusals and the supplied behaviour are combined"


def test_a_refused_deletion_keeps_the_record_beside_the_branch() -> None:
    """A branch Git will not delete keeps the record of its own boundary.

    The tombstone preserves the tip either way, so a refusal costs the run no
    tip it would have to report as lost. Clearing the record before Git is
    asked would cost the branch the only statement of where its own work
    starts, and leave it with neither, so the clear waits for the deletion.
    """
    stubborn = candidate(WORKTREE_BRANCH, 123)
    records = RecordingStackStore()
    adapter = EntombFirstAdapter(
        [marker_for(stubborn)],
        records,
        deletion_failures=[stubborn.branch_name],
    )

    result = run_cleanup(
        [stubborn], cleanup_surfaces(adapter, records), plonk._PlonkMode.HARD
    )

    assert records.entombed == [(stubborn.branch_name, RECORDED_TIP)], (
        "the tip is preserved before Git is asked for the deletion"
    )
    assert not records.cleared, (
        "the record outlives a deletion that never happened, which is the state "
        "the sweep leaves alone"
    )
    assert result.entombed_branches == (stubborn.branch_name,), (
        "the entombment is reported beside the deletion it did not make"
    )
    assert result.failed_branch_deletions == (stubborn.branch_name,), (
        "and the deletion Git refused is reported as the failure it is"
    )


def test_a_record_that_cannot_be_cleared_is_reported_and_the_run_continues(
    capsys: pytest.CaptureFixture[str],
    recording_recorder: RecordingRecorder,
) -> None:
    """A refused clear leaves an orphan, which makes the run incomplete.

    Clearing the record removes the anchor the deletion could not carry away,
    and a refusal leaves a record with no branch — the INV-9 violation the
    sweep exists to repair. The run carries on rather than abandoning the
    remaining candidates, but it does not report success: the sweep runs before
    the removals, so this run cannot repair the orphan it just made and, on an
    otherwise clean repository, no later run is scheduled to either. The branch
    was deleted while its record survived, which is an action the run was asked
    for and did not complete, so the status says so.
    """
    cleaned = candidate(WORKTREE_BRANCH, 123)
    records = RecordingStackStore(clear_failures=[cleaned.branch_name])
    adapter = RecordingGitAdapter([marker_for(cleaned)])

    result = run_cleanup(
        [cleaned], cleanup_surfaces(adapter, records), plonk._PlonkMode.HARD
    )

    assert records.entombed == [(cleaned.branch_name, RECORDED_TIP)], (
        "the tip was preserved before the branch went"
    )
    assert adapter.deleted == [cleaned.branch_name], "and the branch was deleted"
    assert not records.cleared, (
        "the record the store refused to clear is not reported as cleared"
    )
    assert result.entombed_branches == (cleaned.branch_name,), (
        "the tip is preserved and the branch is gone, so neither step failed"
    )
    assert result.is_incomplete(), (
        "the branch was deleted while its record survived, which is a step the "
        "run was asked for and did not complete"
    )
    require_stream(
        capsys.readouterr().err,
        stream(
            f"git-plonk: the record of '{cleaned.branch_name}' could not be "
            "cleared after its deletion: cannot delete "
            f"'{stack_record_git.base_ref_path(cleaned.branch_name)}': the ref "
            "is locked"
        ),
        context="git plonk stderr",
    )
    assert recording_recorder.outcomes("stack_record_sweep") == ["failure"], (
        "the refused clear is recorded as the failure it is"
    )


def test_hard_mode_preserves_the_tip_before_deleting_the_branch() -> None:
    """The tombstone is written while the branch still names the tip."""
    completed = candidate(WORKTREE_BRANCH, 123)
    records = RecordingStackStore()
    adapter = EntombFirstAdapter([marker_for(completed)], records)

    result = run_cleanup(
        [completed],
        cleanup_surfaces(adapter, records),
        plonk._PlonkMode.HARD,
    )

    assert records.entombed == [(completed.branch_name, RECORDED_TIP)], (
        "the branch's tip is preserved as its tombstone"
    )
    assert result.entombed_branches == (completed.branch_name,), (
        "the entombment is reported beside the deletion it made safe"
    )
    assert result.removed_branches == (completed.branch_name,), (
        "the branch is still reported as deleted"
    )
    assert not result.failed_entombments, "a written tombstone is not a failure"


def test_the_post_deletion_clear_is_guarded_against_a_recreated_branch() -> None:
    """The clear after a deletion asks the store to check the branch is gone.

    The branch a hard run deletes had no record of its own in the common case,
    so nothing stops another ``git donkey`` run recreating the name and
    recording it between this run's deletion and its clear. An unconditional
    clear would destroy that new record. The run therefore asks for the guarded
    clear, which checks under the record lock that the branch is still absent.
    """
    completed = candidate(WORKTREE_BRANCH, 123)

    class GuardingStore(RecordingStackStore):
        """Store that records every guarded clear it is asked for."""

        def __init__(self) -> None:
            """Start with no guarded clears recorded."""
            super().__init__()
            self.guarded: list[str] = []

        def clear_orphan_record(self, branch: str) -> bool:
            """Note the guarded call, then make the store double's real answer."""
            self.guarded.append(branch)
            return super().clear_orphan_record(branch)

    records = GuardingStore()

    run_cleanup(
        [completed],
        cleanup_surfaces(EntombFirstAdapter([marker_for(completed)], records), records),
        plonk._PlonkMode.HARD,
    )

    assert records.guarded == [completed.branch_name], (
        "the clear after a deletion goes through the guard that rechecks the "
        "branch, rather than clearing by name alone"
    )
    assert records.cleared == [completed.branch_name], (
        "and the record is cleared once the guard confirms the branch is gone"
    )


def test_hard_mode_refuses_a_branch_whose_own_tip_was_not_preserved() -> None:
    """A tombstone another branch left behind does not excuse the deletion.

    The rule is about one branch, so a store that already holds a tombstone for
    someone else must not be enough for the sweep to delete this one: the
    tombstone the store would not write for the branch being deleted leaves it
    where it is, and the sweep reports that branch's entombment as failed. It
    is only that branch the refusal reaches, which is why the sibling is still
    deleted.
    """
    preserved = candidate(WORKTREE_BRANCH, 123)
    forgotten = candidate(_FORGOTTEN_BRANCH, 124)
    records = RecordingStackStore(entomb_failures=(forgotten.branch_name,))
    records.preserve_tip(_ALREADY_ENTOMBED, RECORDED_TIP)
    records.clear_record(_ALREADY_ENTOMBED)
    adapter = EntombFirstAdapter(
        [marker_for(preserved), marker_for(forgotten)], records
    )

    result = run_cleanup(
        [preserved, forgotten],
        cleanup_surfaces(adapter, records),
        plonk._PlonkMode.HARD,
    )

    assert result.failed_entombments == (forgotten.branch_name,), (
        "the branch whose own tombstone could not be written is reported"
    )
    assert forgotten.branch_name not in [branch for branch, _ in records.entombed], (
        "no tombstone names the tip of the branch that was refused"
    )
    assert forgotten.branch_name not in adapter.deleted, (
        "so the branch nothing preserves is left where it is"
    )
    assert preserved.branch_name in adapter.deleted, (
        "and the refusal reaches only the branch whose own tombstone is missing"
    )


def test_hard_mode_reports_a_branch_name_the_store_will_not_read() -> None:
    """A name the record store refuses is one more failed entombment.

    ``preserve_tip`` documents two refusals — a tombstone Git would not write,
    and a branch name that would be unsafe in a ref path — and the cleanup
    answers both the same way: the tip was not preserved, so the branch is left
    where it is and the run reports the tombstone it could not make rather than
    ending on it. The name here is one the writer's own validator refuses, so
    the refusal the run meets is the store's rather than the double's opinion
    of a name.

    No branch Git has stored carries the name — Git reserves the suffix, so the
    selection cannot presently produce it — and what is pinned here is the
    handler's contract, which is written against the store's documented
    refusals rather than against the names a run has happened to meet.
    """
    unsafe = candidate(_UNSAFE_BRANCH, 125)
    records = RecordingStackStore()
    adapter = EntombFirstAdapter([marker_for(unsafe)], records)

    result = run_cleanup(
        [unsafe],
        cleanup_surfaces(adapter, records),
        plonk._PlonkMode.HARD,
    )

    assert result.failed_entombments == (unsafe.branch_name,), (
        "a name the store refuses is reported as a failed entombment"
    )
    assert unsafe.branch_name not in adapter.deleted, (
        "and the branch nothing preserves is left where it is"
    )


def test_default_mode_preserves_no_tip() -> None:
    """Default mode deletes no branch, so it has no tip to preserve."""
    completed = candidate(WORKTREE_BRANCH, 123)
    records = RecordingStackStore()
    adapter = RecordingGitAdapter([marker_for(completed)])

    result = run_cleanup(
        [completed],
        cleanup_surfaces(adapter, records),
        plonk._PlonkMode.DEFAULT,
    )

    assert not records.entombed, "a branch that survives keeps naming its own tip"
    assert not result.entombed_branches, "nothing was preserved and nothing is claimed"


def test_an_unpreservable_tip_keeps_the_branch_and_fails_the_run() -> None:
    """A branch is never deleted without the tombstone that survives it."""
    completed = candidate(WORKTREE_BRANCH, 123)
    records = RecordingStackStore(entomb_failures=[completed.branch_name])
    adapter = RecordingGitAdapter([marker_for(completed)])

    result = run_cleanup(
        [completed],
        cleanup_surfaces(adapter, records),
        plonk._PlonkMode.HARD,
    )

    assert result.failed_entombments == (completed.branch_name,), (
        "the branch whose tip could not be preserved is reported"
    )
    assert result.removed_worktrees == (completed.worktree_path,), (
        "the worktree really did go; only the branch was held back"
    )
    assert not result.removed_branches, "a branch with no tombstone is not deleted"
    assert not result.failed_branch_deletions, (
        "nothing was asked of Git, so no deletion failed"
    )
    assert not adapter.deleted, "Git is never asked to delete the branch"
    assert result.is_incomplete(), "the run did not do everything it was asked to"


def test_a_branch_already_gone_is_reported_as_a_failed_deletion() -> None:
    """A branch that vanished before the run is not a branch to entomb."""
    completed = candidate(WORKTREE_BRANCH, 123)
    records = RecordingStackStore(branch_tips={completed.branch_name: None})
    adapter = RecordingGitAdapter([marker_for(completed)])

    result = run_cleanup(
        [completed],
        cleanup_surfaces(adapter, records),
        plonk._PlonkMode.HARD,
    )

    assert result.failed_branch_deletions == (completed.branch_name,), (
        "the deletion the run could not do is what is reported"
    )
    assert not records.entombed, "no tombstone is invented for a tip nobody read"
    assert not result.entombed_branches, "nothing was preserved, so nothing is claimed"
    assert not adapter.deleted, "Git is never asked to delete a branch that is gone"
