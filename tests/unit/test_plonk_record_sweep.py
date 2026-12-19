"""Unit tests for the record housekeeping a completed sweep performs.

The sweep rescues or clears orphans and prunes stale tombstones by the window
the repository names, and the refusals around those steps stop a run before it
touches a worktree or leave the record where the tip demands. These tests pin
what the sweep reports and what its window protects; the writes around each
deleted branch are in ``test_plonk_record_lifecycle.py``.
"""

from __future__ import annotations

import dataclasses
import typing as typ

import pytest

from git_donkey import plonk, stack_store
from tests.output_assertions import require_stream, stream
from tests.unit.plonk_cleanup_helpers import (
    RECORDED_TIP,
    WORKTREE_BRANCH,
    CleanupRunOptions,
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


def test_a_recreated_branch_skipped_by_the_sweep_is_not_reported_as_cleared() -> None:
    """A skipped branch keeps its record and is not listed as a cleared orphan."""
    completed = candidate(WORKTREE_BRANCH, 123)
    rescued, cleared, recreated = (
        "issue-456-orphaned",
        "issue-789-cleared",
        "issue-012-recreated",
    )
    records = RecordingStackStore(
        orphaned=(rescued, cleared, recreated),
        preservable=(rescued, recreated),
        skipped=(recreated,),
    )
    adapter = RecordingGitAdapter([marker_for(completed)])

    result = run_cleanup(
        [completed],
        cleanup_surfaces(adapter, records),
        plonk._PlonkMode.DEFAULT,
    )

    assert result.swept_records == (rescued,), (
        "only the genuinely rescued orphan is reported under tip preserved"
    )
    assert result.unrescuable_records == (cleared,), (
        "a skipped branch is excluded from the cleared-without-tip report"
    )
    assert recreated not in result.unrescuable_records, (
        "a branch that exists again must not be reported as cleared"
    )
    summary = plonk._render_summary(result)
    assert recreated not in summary, (
        "a skipped branch is not listed under swept records at all"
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
