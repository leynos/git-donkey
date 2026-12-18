"""Unit tests for the record lifecycle a completed sweep leaves behind.

A ``git-plonk`` cleanup run makes three writes around every branch it finishes
with: it preserves the branch's tip as a tombstone, deletes the branch, and
clears the live record the tombstone replaces. These tests pin what those
writes owe each other — a branch is never deleted without its tombstone, a
refusal leaves the record beside the branch, and a clear the store refuses is
reported rather than fatal — together with the record housekeeping the sweep
performs beside them: the orphans it rescues or clears, the stale tombstones
it prunes by the window it names, and the refusals that stop a run before any
worktree is touched.

The workflow's own examples live in ``test_plonk_cleanup.py``, the batch rules
they generalise in ``test_plonk_cleanup_properties.py``, and the doubles and
builders all three share in ``plonk_cleanup_helpers``.
"""

from __future__ import annotations

import dataclasses
import typing as typ

import pytest

from git_donkey import plonk, stack_record_git, stack_store
from tests.output_assertions import require_stream, stream
from tests.unit.plonk_cleanup_helpers import (
    RECORDED_TIP,
    WORKTREE_BRANCH,
    AdapterBehaviour,
    CleanupRunOptions,
    EntombFirstAdapter,
    RecordingGitAdapter,
    RecordingStackStore,
    SecondCheckoutAdapter,
    TransientEntombStore,
    UnnameableStackStore,
    candidate,
    cleanup_surfaces,
    marker_for,
    run_cleanup,
    second_worktree,
)

if typ.TYPE_CHECKING:
    from tests.observability_helpers import RecordingRecorder

# Exit codes a record step reports with when it could not be taken, and when
# the run was never usable at all.
_FAILURE_EXIT_CODE = 1
_USAGE_EXIT_CODE = 2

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


def test_a_sweep_separates_the_orphan_it_rescued_from_the_one_it_cleared() -> None:
    """An orphan with no record left has no tip, and is not reported as rescued."""
    completed = candidate(WORKTREE_BRANCH, 123)
    rescued, cleared = "issue-456-orphaned", "issue-789-cleared"
    records = RecordingStackStore(
        orphaned=(rescued, cleared),
        preservable=(rescued,),
    )
    adapter = RecordingGitAdapter([marker_for(completed)])

    result = run_cleanup(
        [completed],
        cleanup_surfaces(adapter, records),
        plonk._PlonkMode.DEFAULT,
    )

    assert records.swept == [(rescued, cleared)], (
        "one sweep clears every orphan the reader found"
    )
    assert result.swept_records == (rescued,), "only the parsed record yields a tip"
    assert result.unrescuable_records == (cleared,), (
        "the orphan Git deleted alone is reported as having no tip to preserve"
    )


def test_a_prune_names_the_window_it_applied() -> None:
    """The summary must say what the tombstones were pruned by."""
    completed = candidate(WORKTREE_BRANCH, 123)
    records = RecordingStackStore(stale=("issue-456-stale",), expire="30.days.ago")
    adapter = RecordingGitAdapter([marker_for(completed)])

    result = run_cleanup(
        [completed],
        cleanup_surfaces(adapter, records),
        plonk._PlonkMode.DEFAULT,
    )

    assert records.pruned == ["30.days.ago"], "the configured window is what prunes"
    assert result.pruned_tombstones == ("issue-456-stale",), (
        "the pruned tombstones are reported"
    )
    assert result.tombstone_expire == "30.days.ago", (
        "the window actually used is reported beside them"
    )
    summary = plonk._render_summary(result)

    # The renderer returns the summary without a final newline; ``print`` adds
    # it when the command writes the report, so the comparison here is exact
    # without one. The stream the command prints is pinned with the newline in
    # ``test_plonk_cleanup``.
    assert summary == "\n".join((
        "git-plonk: mode=default",
        "Removed worktrees:",
        f"- {completed.worktree_path} (completed by marker (#123))",
        "Pruned tombstones (older than 30.days.ago):",
        "- issue-456-stale",
    )), (
        "a mistyped window is visible in the summary rather than silently "
        f"effective, got:\n{summary}"
    )


def test_an_unusable_window_stops_the_run_before_anything_is_touched(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A window Git reads as *now* would prune every tombstone, so it is refused."""
    completed = candidate(WORKTREE_BRANCH, 123)
    records = RecordingStackStore(unusable_expiry=True)
    adapter = RecordingGitAdapter([marker_for(completed)])

    with pytest.raises(SystemExit) as excinfo:
        run_cleanup(
            [completed],
            cleanup_surfaces(adapter, records),
            plonk._PlonkMode.HARD,
        )

    assert excinfo.value.code == _USAGE_EXIT_CODE, (
        "an unusable configuration is a usage error"
    )
    assert not adapter.removed, "no worktree is removed before the window is read"
    assert not records.swept, "no orphan is swept behind a broken window"
    assert not records.pruned, "no tombstone is pruned behind a broken window"
    assert not records.entombed, "the branch is not entombed behind a broken window"
    require_stream(
        capsys.readouterr().err,
        stream(
            "git-plonk: the stack record retention window is unusable: the "
            f"configured {stack_store.TOMBSTONE_EXPIRE_KEY} names no past instant"
        ),
        context="git plonk stderr",
    )


@pytest.mark.parametrize("dry_run", [True, False], ids=["dry-run", "sweep"])
def test_an_orphan_name_the_store_cannot_read_stops_the_run(
    capsys: pytest.CaptureFixture[str],
    recording_recorder: RecordingRecorder,
    *,
    dry_run: bool,
) -> None:
    """A name Git will not accept in a ref path stops the run, not the sweep.

    The record namespace is not this command's alone: a ref under
    ``refs/stack-bases/`` may begin with ``-``, which Git allows and the anchor
    path does not, so reading that name raises ``ValueError`` from the store
    rather than reporting an orphan. The sweep is repository-wide, so the raise
    has to stop the run before a single worktree is removed — and a dry run
    reads every orphan's anchor too, so it stops on exactly the same name.

    The failure is recorded as a malformed record rather than as a Git command
    error, because that is what the name is: the record was written for a
    branch whose name the anchor path cannot spell.
    """
    completed = candidate(WORKTREE_BRANCH, 123)
    records = UnnameableStackStore(orphaned=("--upload-pack=x",))
    adapter = RecordingGitAdapter([marker_for(completed)])

    with pytest.raises(SystemExit) as excinfo:
        run_cleanup(
            [completed],
            cleanup_surfaces(adapter, records),
            plonk._PlonkMode.HARD,
            options=CleanupRunOptions(dry_run=dry_run),
        )

    assert excinfo.value.code == _FAILURE_EXIT_CODE, (
        "a record that cannot be read is a run that did not finish"
    )
    assert not adapter.removed, "no worktree is removed behind an unreadable name"
    require_stream(
        capsys.readouterr().err,
        stream(
            "git-plonk: the stack record sweep failed: invalid ref path component "
            "'--upload-pack=x': it begins with '-'"
        ),
        context="git plonk stderr",
    )
    assert recording_recorder.error_kinds("stack_record_sweep") == [
        "stack_record_malformed"
    ], "a name the store will not read is recorded as the malformed record it is"


def test_two_worktrees_on_one_branch_name_it_once_when_it_is_entombed() -> None:
    """A branch two worktrees hold is listed as entombed once, not once each.

    Only the first candidate's deletion is refused, because the second worktree
    still has the branch checked out. The second candidate then deletes it, and
    both candidates' tips were preserved, so a tally that appended per candidate
    would report the branch twice — and the summary would name it twice.
    """
    shared = candidate(WORKTREE_BRANCH, 123)
    other = second_worktree(shared)
    adapter = SecondCheckoutAdapter([marker_for(shared)], shared.branch_name)
    records = RecordingStackStore()

    result = run_cleanup(
        [shared, other],
        cleanup_surfaces(adapter, records),
        plonk._PlonkMode.HARD,
    )

    assert result.entombed_branches == (shared.branch_name,), (
        "the branch is listed once however many worktrees held it"
    )
    assert result.removed_branches == (shared.branch_name,), (
        "and its deletion is listed once too"
    )


def test_a_failed_entombment_is_forgotten_when_a_later_candidate_deletes() -> None:
    """A branch kept by one candidate and deleted by a later one is not both.

    A transient preservation failure for the first worktree can succeed for the
    second, which then deletes the branch. Reporting the branch as kept after
    it was deleted contradicts the summary and leaves the run incomplete over a
    failure that later resolved, so the failure is reconciled against the final
    set of removed branches, exactly as a failed deletion already is.
    """
    shared = candidate(WORKTREE_BRANCH, 123)
    other = second_worktree(shared)
    adapter = RecordingGitAdapter([marker_for(shared)])
    records = TransientEntombStore(refuse_once=shared.branch_name)

    result = run_cleanup(
        [shared, other],
        cleanup_surfaces(adapter, records),
        plonk._PlonkMode.HARD,
    )

    assert result.removed_branches == (shared.branch_name,), (
        "the second candidate's preservation succeeded and it deleted the branch"
    )
    assert not result.failed_entombments, (
        "so the first candidate's transient failure is not reported as a kept branch"
    )
    assert not result.is_incomplete(), (
        "and the run is complete, because every branch it owed a deletion for is gone"
    )


def test_a_branch_moved_after_preflight_is_not_deleted_or_entombed() -> None:
    """A branch that moved after preflight must survive at its assessed commit.

    The sweep recorded commit A, and the preflight saw the worktree at A. The
    branch can then move to B before the branch-deletion boundary reads its
    tip. Preserving B and deleting the branch would remove an unassessed commit
    and attach a tombstone to it, so the deletion is refused and neither write
    happens.
    """
    recorded = "a" * 40
    unassessed = "b" * 40
    completed = dataclasses.replace(
        candidate(WORKTREE_BRANCH, 123),
        commit_id=recorded,
    )
    adapter = RecordingGitAdapter([marker_for(completed)])
    records = RecordingStackStore(branch_tips={WORKTREE_BRANCH: unassessed})

    result = run_cleanup(
        [completed],
        cleanup_surfaces(adapter, records),
        plonk._PlonkMode.HARD,
    )

    assert result.failed_branch_deletions == (WORKTREE_BRANCH,), (
        "the moved branch is reported as a failed deletion"
    )
    assert not records.entombed, "no tombstone is written for the unassessed tip"
    assert not adapter.deleted, "and the branch is not deleted"
    assert not result.removed_branches, "no removal is claimed"


def test_the_deletion_is_bound_to_the_assessed_tip_the_tombstone_preserves() -> None:
    """The commit preserved and deleted is the assessed commit, not a later tip.

    When the branch still names the assessed commit at the deletion boundary,
    the tombstone and the conditional deletion both name that same commit.
    Conditioning the deletion on the recorded commit alone is not enough,
    because a branch could move away and back; binding it to the preserved tip
    makes the two name one assessed commit.
    """
    recorded = "a" * 40
    completed = dataclasses.replace(
        candidate(WORKTREE_BRANCH, 123),
        commit_id=recorded,
    )
    adapter = RecordingGitAdapter([marker_for(completed)])
    records = RecordingStackStore(branch_tips={WORKTREE_BRANCH: recorded})

    result = run_cleanup(
        [completed],
        cleanup_surfaces(adapter, records),
        plonk._PlonkMode.HARD,
    )

    assert records.entombed == [(WORKTREE_BRANCH, recorded)], (
        "the tombstone preserves the assessed tip"
    )
    assert adapter.deletion_commits == [recorded], (
        "and the deletion is conditioned on that same assessed tip"
    )
    assert result.removed_branches == (WORKTREE_BRANCH,), "the branch was deleted"


def test_a_git_failure_clearing_after_deletion_is_reported_and_continues(
    capsys: pytest.CaptureFixture[str],
    recording_recorder: RecordingRecorder,
) -> None:
    """An unhandled Git error from the post-deletion clear is a failure result."""
    from git import GitCommandError

    cleaned = candidate(WORKTREE_BRANCH, 123)
    adapter = RecordingGitAdapter([marker_for(cleaned)])

    class FailingClearStore(RecordingStackStore):
        """Store whose guarded clear raises a raw Git error, not a store error."""

        @typ.override
        def clear_orphan_record(self, branch: str) -> bool:
            """Raise the raw Git error a store clear can leak through."""
            msg = "fatal: cannot read branch tip"
            exc = GitCommandError(("git", "rev-parse"), 128)
            exc.stderr = msg
            raise exc

    records = FailingClearStore()
    records.branch_tips[WORKTREE_BRANCH] = RECORDED_TIP

    result = run_cleanup(
        [cleaned],
        cleanup_surfaces(adapter, records),
        plonk._PlonkMode.HARD,
    )

    assert result.entombed_branches == (WORKTREE_BRANCH,), (
        "the deleted branch is entombed"
    )
    assert result.removed_branches == (WORKTREE_BRANCH,), (
        "the deleted branch is reported removed"
    )
    assert result.is_incomplete(), "the failed clear makes the run incomplete"
    require_stream(
        capsys.readouterr().err,
        stream(
            f"git-plonk: the record of '{WORKTREE_BRANCH}' could not be cleared "
            "after its deletion: fatal: cannot read branch tip"
        ),
        context="git plonk stderr",
    )
    assert recording_recorder.outcomes("stack_record_sweep") == ["failure"], (
        "the failed clear is recorded as a failure"
    )
