"""Perform the removals one completed git-plonk sweep planned.

Every candidate that reaches this module already has completion evidence. The
work here is the irreversible half: run the cleanliness preflight, remove the
worktree without ``--force``, and, in hard mode only, delete the local branch
once its worktree is gone. A refusal is reported and skipped rather than
raised, so one stubborn worktree cannot abandon the candidates behind it.

Hard mode also owns the record lifecycle around a deletion: the branch's tip is
preserved as a tombstone while the branch still names it, the branch is
deleted, and the live record is cleared only once the branch has gone. The
repository-wide half of that lifecycle — resolving the retention window,
sweeping records orphaned by a plain ``git branch -d``, and pruning stale
tombstones — runs first, before any worktree is touched, so a window that
cannot be read stops the run while the candidates are still whole.

The result is a tally rather than a summary: what was removed, what was
skipped, what the record lifecycle preserved or cleared, and which branch
deletions failed. Rendering belongs to :mod:`git_donkey.plonk_summary`.
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git import GitCommandError

from git_donkey import helpers, stack_record_faults, stack_record_ports, stack_writes
from git_donkey.plonk_adapters import _GitWorktreeAdapter
from git_donkey.plonk_records import (
    _SKIP_REASON_LABELS,
    GIT_PLONK_PREFIX,
    _CandidateOutcome,
    _GitPort,
    _PlonkContext,
    _PlonkMode,
    _RemovableCandidate,
    _RemovalEvidence,
    _SkippedWorktree,
    _SkipReason,
    _UnverifiedWorktree,
)
from git_donkey.plonk_workflow import (
    _BRANCH_DELETION_ACTION,
    _REMOVE_WORKTREE_ACTION,
    _CandidateLeftEvent,
    _log_candidate_left,
    _log_planned_action,
    _record_failure,
    _record_signal_step,
    _record_step,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from git_donkey.plonk_completion import _SweepState


@dataclasses.dataclass(slots=True)
class _CleanupTally:
    """What one sweep removed, skipped, and failed to delete.

    Attributes
    ----------
    removed_worktrees : list[Path]
        Worktrees removed, or planned for removal in a dry run.
    removal_evidence : list[_RemovalEvidence]
        The evidence behind each entry in ``removed_worktrees``.
    removed_branches : list[str]
        Branches deleted, or planned for deletion in a dry run.
    skipped_worktrees : list[_SkippedWorktree]
        Completed worktrees Git would not discard, and why.
    failed_branch_deletions : list[str]
        Branches Git refused to delete after their worktree was removed.
    entombed_branches : list[str]
        Branches whose tip a tombstone preserved, before the deletion.
    failed_entombments : list[str]
        Branches whose tip could not be preserved, and which therefore survive.
    uncleared_records : list[str]
        Branches that were deleted while their live record could not be
        cleared, leaving an orphan this run cannot repair.
    unverified_worktrees : list[_UnverifiedWorktree]
        Candidates no completion tier resolved. They are filled by the
        composition root rather than by the cleanup loop, because resolution
        happens before any candidate reaches it.
    inspected : int
        Worktrees the run looked at, set by the composition root.

    """

    removed_worktrees: list[Path] = dataclasses.field(default_factory=list)
    removal_evidence: list[_RemovalEvidence] = dataclasses.field(default_factory=list)
    removed_branches: list[str] = dataclasses.field(default_factory=list)
    skipped_worktrees: list[_SkippedWorktree] = dataclasses.field(default_factory=list)
    failed_branch_deletions: list[str] = dataclasses.field(default_factory=list)
    entombed_branches: list[str] = dataclasses.field(default_factory=list)
    failed_entombments: list[str] = dataclasses.field(default_factory=list)
    uncleared_records: list[str] = dataclasses.field(default_factory=list)
    unverified_worktrees: list[_UnverifiedWorktree] = dataclasses.field(
        default_factory=list
    )
    inspected: int = 0


def _candidate_skip_event(reason: _SkipReason) -> _CandidateLeftEvent:
    """Return the structured-log event for a skipped candidate."""
    return _CandidateLeftEvent(
        "Skipping git-plonk candidate",
        "skip_worktree",
        reason.value,
    )


def _preflight_reason(
    removable: _RemovableCandidate,
    state: _SweepState,
) -> _SkipReason | None:
    """Return why the candidate cannot be discarded, or ``None`` when it can.

    Git refuses to remove a locked registration, so reporting the skip while
    planning keeps a preview honest instead of promising a removal that the
    real run cannot perform.

    Returns
    -------
    _SkipReason | None
        The reason to leave the candidate alone, or ``None`` when it may be
        cleaned.

    """
    candidate = removable.candidate
    if candidate.is_locked:
        return _SkipReason.LOCKED
    adapter: _GitPort = state.adapter
    return adapter.skip_reason(
        candidate.worktree_path,
        expected_branch=candidate.branch_name,
        expected_commit=candidate.commit_id,
    )


def _remove_candidate_worktree(
    removable: _RemovableCandidate,
    state: _SweepState,
) -> _CandidateOutcome | None:
    """Remove or plan one worktree, returning an outcome when it was skipped."""
    candidate = removable.candidate
    adapter: _GitPort = state.adapter
    _log_planned_action(
        removable,
        state.mode,
        _REMOVE_WORKTREE_ACTION,
        dry_run=state.options.dry_run,
    )
    if state.options.dry_run:
        return None
    if not adapter.remove_worktree(candidate.worktree_path):
        _log_candidate_left(
            candidate,
            state.mode,
            _candidate_skip_event(_SkipReason.REMOVAL_FAILED),
        )
        _record_failure("worktree_removal", state.mode, error_kind="git_command_error")
        return _CandidateOutcome(skip_reason=_SkipReason.REMOVAL_FAILED)
    _record_signal_step(
        "worktree_removal",
        "success",
        state.mode,
        removable.evidence,
    )
    return None


def _preserve_tip(
    removable: _RemovableCandidate,
    tip: str,
    state: _SweepState,
) -> Exception | None:
    """Preserve ``removable``'s tip as a tombstone, before the branch goes.

    The tombstone is written while the branch still exists, because the
    deletion that follows takes the tip with it if Git lets it: the reverse
    order would lose the only record of that commit outright.

    Parameters
    ----------
    removable : _RemovableCandidate
        Completed candidate whose branch is about to be deleted.
    tip : str
        Commit the branch names now, read before this call.
    state : _SweepState
        Adapter, mode, options, and the record store the tombstone is written
        through.

    Returns
    -------
    Exception | None
        The refusal that kept the tombstone from being written, or ``None``
        when one now names the tip. The refusal is answered rather than only
        reported, so the caller can record which of the store's documented
        refusals it met instead of guessing one.

    """
    branch_name = removable.candidate.branch_name
    try:
        state.records.preserve_tip(branch_name, tip)
    except (stack_record_ports.StackRecordError, ValueError) as exc:
        _record_failure(
            "stack_record_entomb",
            state.mode,
            error_kind=stack_record_faults.refusal_kind(exc),
        )
        helpers._eprint(
            f"{GIT_PLONK_PREFIX}: failed to preserve the tip of '{branch_name}': {exc}"
        )
        return exc
    _record_step("stack_record_entomb", "success", state.mode)
    return None


def _failure_detail(exc: BaseException) -> str:
    """Return the most specific message Git reported for a failure."""
    if isinstance(exc, GitCommandError):
        stderr = exc.stderr
        if isinstance(stderr, bytes):
            stderr = stderr.decode(errors="replace")
        lines = (stderr or "").strip().splitlines()
        if lines:
            return lines[0]
    return str(exc)


def _clear_record(
    removable: _RemovableCandidate,
    state: _SweepState,
) -> bool:
    """Clear the live record of a branch this run has just deleted.

    The deletion takes the branch's configuration with it, so what is left to
    clear is the anchor ref the record was written through. A refusal leaves a
    record with no branch — the INV-9 violation the sweep exists to repair — so
    it is reported and the run carries on rather than abandoning the candidates
    after this one.

    The clear is asked for as the orphan guard, not as an unconditional one,
    because the branch it is clearing had no record of its own in the common
    case and so causes none to have been written for it: another ``git donkey``
    run can recreate the name and record it between this run's deletion and this
    call. The guard checks under the record lock that the branch is still gone,
    so a recreated branch keeps the record that attests its own boundary.

    Parameters
    ----------
    removable : _RemovableCandidate
        Completed candidate whose branch has been deleted.
    state : _SweepState
        Adapter, mode, options, and the record store the record is cleared
        through.

    Returns
    -------
    bool
        Whether the record was cleared. A ``False`` leaves an orphan whose
        repair is owed by the run that made it.

    """
    branch_name = removable.candidate.branch_name
    try:
        state.records.clear_orphan_record(branch_name)
    except (
        GitCommandError,
        stack_record_ports.StackRecordError,
        ValueError,
    ) as exc:
        _record_failure(
            "stack_record_sweep",
            state.mode,
            error_kind=stack_record_faults.refusal_kind(exc),
        )
        helpers._eprint(
            f"{GIT_PLONK_PREFIX}: the record of '{branch_name}' could not be "
            f"cleared after its deletion: {_failure_detail(exc)}"
        )
        return False
    return True


def _delete_candidate_branch(
    removable: _RemovableCandidate,
    state: _SweepState,
) -> _CandidateOutcome:
    """Delete or plan the branch of a removed candidate in hard mode.

    The deletion is conditional on the branch still pointing at the commit the
    sweep recorded, so work committed during the sweep keeps its branch. Only
    the first worktree that accounts for a branch plans or deletes it, so two
    worktrees on one branch produce one summary entry.

    The tip is preserved as a tombstone while the branch still names it, so a
    parent a surviving child depends on stays reachable after the deletion. A
    branch whose tip could not be preserved is not deleted at all, and the live
    record is cleared only once the deletion has happened: a refused deletion
    therefore leaves the branch with the record that attests its own boundary,
    beside the tombstone that names the tip the run preserved.

    Returns
    -------
    _CandidateOutcome
        A branch-deletion failure when Git refused, ``branch_removed`` when
        this candidate owns the removal entry, otherwise neither.

    """
    candidate = removable.candidate
    adapter: _GitPort = state.adapter
    branch_name = candidate.branch_name
    if branch_name in state.handled_branches:
        return _CandidateOutcome()
    _log_planned_action(
        removable,
        state.mode,
        _BRANCH_DELETION_ACTION,
        dry_run=state.options.dry_run,
    )
    if state.options.dry_run:
        state.handled_branches.add(branch_name)
        return _CandidateOutcome(branch_removed=True, entombed=True)

    assessed = candidate.commit_id
    tip = state.records.branch_tip(branch_name)
    moved = assessed is not None and tip != assessed
    if tip is None or moved:
        # A branch already gone has no tip to preserve, and a branch that moved
        # after preflight would preserve a commit this run did not assess. Both
        # refuse the deletion and leave the branch and its live record untouched.
        _record_failure("branch_deletion", state.mode, error_kind="git_command_error")
        return _CandidateOutcome(branch_deletion_failed=True)
    refusal = _preserve_tip(removable, tip, state)
    if refusal is not None:
        return _CandidateOutcome(entomb_failed=True)

    # The deletion is conditioned on the tip the tombstone just preserved, and
    # that tip is required to be the commit this candidate was assessed at. The
    # preflight checked the worktree, but the branch can move after it; the
    # boundary check above ensures the tombstone and the deleted commit are the
    # assessed one rather than an unassessed move.
    if not adapter.delete_branch(branch_name, expected_commit=tip):
        _record_failure("branch_deletion", state.mode, error_kind="git_command_error")
        return _CandidateOutcome(branch_deletion_failed=True, entombed=True)
    state.handled_branches.add(branch_name)
    _record_step("branch_deletion", "success", state.mode)
    cleared = _clear_record(removable, state)
    return _CandidateOutcome(branch_removed=True, entombed=True, record_cleared=cleared)


def _clean_completed_candidate(
    removable: _RemovableCandidate,
    state: _SweepState,
) -> _CandidateOutcome:
    """Clean one completed candidate, reporting what held it back instead.

    A candidate is only touched when Git would discard it unprompted, so a
    completed worktree holding uncommitted or untracked work survives the run
    and is reported. Its local branch survives with it, even in hard mode: the
    branch is only safe to delete once its worktree is gone. A branch Git then
    refuses to delete is reported separately, because that candidate's worktree
    really did go.

    Parameters
    ----------
    removable : _RemovableCandidate
        Completed candidate and the evidence that completed it.
    state : _SweepState
        Adapter, mode, options, and the record store the sweep runs with.

    Returns
    -------
    _CandidateOutcome
        What the candidate contributed: a skip reason, an entombment, a
        branch-deletion failure, or none of them when it was cleaned as
        planned.

    """
    candidate = removable.candidate
    mode = state.mode
    reason = _preflight_reason(removable, state)
    if reason is not None:
        _log_candidate_left(candidate, mode, _candidate_skip_event(reason))
        _record_step(
            "worktree_preflight",
            "skipped",
            mode,
            skip_reason=_SKIP_REASON_LABELS[reason],
        )
        return _CandidateOutcome(skip_reason=reason)

    _record_step("worktree_preflight", "success", mode)
    removal_outcome = _remove_candidate_worktree(removable, state)
    if removal_outcome is not None:
        return removal_outcome
    if mode is not _PlonkMode.HARD:
        return _CandidateOutcome()
    return _delete_candidate_branch(removable, state)


def _tally_candidate(
    tally: _CleanupTally,
    pair: _RemovableCandidate,
    outcome: _CandidateOutcome,
) -> None:
    """Add one candidate's outcome to the running tally.

    A branch's entry is written once however many worktrees held it, because the
    outcome of the second candidate on a branch is the one that decides it.

    Parameters
    ----------
    tally : _CleanupTally
        Tally the outcome is added to.
    pair : _RemovableCandidate
        Candidate the outcome belongs to.
    outcome : _CandidateOutcome
        What cleaning the candidate did.

    """
    if outcome.skip_reason is not None:
        tally.skipped_worktrees.append(
            _SkippedWorktree(pair.candidate.worktree_path, outcome.skip_reason)
        )
        return
    tally.removed_worktrees.append(pair.candidate.worktree_path)
    tally.removal_evidence.append(
        _RemovalEvidence(pair.candidate.worktree_path, pair.evidence)
    )
    _tally_branch(tally, pair.candidate.branch_name, outcome)


def _tally_branch(
    tally: _CleanupTally,
    branch_name: str,
    outcome: _CandidateOutcome,
) -> None:
    """Record what happened to one branch, once however many worktrees held it."""
    if outcome.branch_removed and not outcome.record_cleared:
        tally.uncleared_records.append(branch_name)
    if outcome.entombed and branch_name not in tally.entombed_branches:
        tally.entombed_branches.append(branch_name)
    if outcome.entomb_failed:
        tally.failed_entombments.append(branch_name)
        return
    if outcome.branch_deletion_failed:
        tally.failed_branch_deletions.append(branch_name)
    elif outcome.branch_removed:
        tally.removed_branches.append(branch_name)


def _reconcile_failures(tally: _CleanupTally) -> None:
    """Drop failures for branches a later candidate ultimately removed.

    A branch refused for one worktree may have been preserved and deleted by a
    later candidate once its last checkout was removed; the final state is
    removed, so neither the deletion failure nor the entombment failure is
    reported for a branch that is gone.

    Parameters
    ----------
    tally : _CleanupTally
        Tally whose failure lists are reconciled in place.

    """
    removed = set(tally.removed_branches)
    tally.failed_branch_deletions = [
        branch for branch in tally.failed_branch_deletions if branch not in removed
    ]
    tally.failed_entombments = [
        branch for branch in tally.failed_entombments if branch not in removed
    ]


def _clean_removable(
    state: _SweepState,
    removable: typ.Sequence[_RemovableCandidate],
) -> _CleanupTally:
    """Clean every removable candidate, collecting what the run did."""
    tally = _CleanupTally()
    for pair in removable:
        _tally_candidate(tally, pair, _clean_completed_candidate(pair, state))
    _reconcile_failures(tally)
    return tally


def _configured_expiry(records: stack_writes.StackRecordWriter) -> str:
    """Return the retention window tombstones are pruned by.

    The window is resolved before the run touches anything, because Git reads
    a date expression it cannot parse as *now*, and a window of no length
    prunes every tombstone in the repository. A typo must stop the run rather
    than empty it.

    Parameters
    ----------
    records : stack_writes.StackRecordWriter
        Store holding the repository the window is configured in.

    Returns
    -------
    str
        The configured window, or the documented default when unset.

    """
    try:
        return records.expiry()
    except (GitCommandError, ValueError) as exc:
        helpers._die(
            GIT_PLONK_PREFIX,
            f"the stack record retention window is unusable: {exc}",
            2,
        )


def _swept(
    records: stack_writes.StackRecordWriter,
    orphans: cabc.Sequence[str],
    mode: _PlonkMode,
    *,
    dry_run: bool,
) -> tuple[str, ...]:
    """Return the orphans a sweep rescues, or stop the run before it writes.

    Both halves of the sweep are read here, because both fail the same way: a
    sweep reads every orphan's anchor ref, and a name Git would not accept in a
    ref path — one under the record namespace that begins with ``-``, for
    instance — raises rather than reporting an orphan it could not classify.
    The sweep is repository-wide, so that stop comes before the first worktree
    is removed rather than after the cleanup was half done. A dry run takes the
    read half alone and stops on exactly the same names, so a run that only
    reports what it would do is not the run that discovers a name it cannot
    read.

    Parameters
    ----------
    records : stack_writes.StackRecordWriter
        Store holding the records and the tombstones.
    orphans : collections.abc.Sequence[str]
        Branch names to clear, as reported by ``orphans``.
    mode : _PlonkMode
        Cleanup mode, carried into the observability record.
    dry_run : bool
        When true, read which tips a sweep would preserve without writing any.

    Returns
    -------
    tuple[str, ...]
        The orphans whose recorded tip a sweep preserves.

    Raises
    ------
    SystemExit
        If a record cannot be read or cleared, whether the store refused the
        read or Git refused a command the read was made of.

    """
    try:
        if dry_run:
            return records.rescuable(orphans)
        return records.sweep(orphans)
    except (stack_record_ports.StackRecordError, GitCommandError, ValueError) as exc:
        _record_failure(
            "stack_record_sweep", mode, error_kind=stack_record_faults.refusal_kind(exc)
        )
        helpers._die(GIT_PLONK_PREFIX, f"the stack record sweep failed: {exc}", 1)


def _sweep_orphans(
    records: stack_writes.StackRecordWriter,
    mode: _PlonkMode,
    *,
    dry_run: bool,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Clear the records of branches that have gone.

    A sweep repairs INV-9 for every orphan, but only an orphan whose record
    still parses yields a tombstone: when the branch was deleted through Git
    alone, the configuration went with it and there is no tip left to
    preserve. The two outcomes are reported apart, because a summary that
    named them alike would claim a rescue that did not happen.

    Parameters
    ----------
    records : stack_writes.StackRecordWriter
        Store holding the records and the tombstones.
    mode : _PlonkMode
        Cleanup mode, carried into the observability record.
    dry_run : bool
        When true, report what a sweep would preserve without writing it.

    Returns
    -------
    tuple[tuple[str, ...], tuple[str, ...]]
        The orphans whose tip is preserved, and the orphans cleared with no
        tip to preserve.

    Raises
    ------
    SystemExit
        If the orphans cannot be listed or a record cannot be cleared. The
        sweep is repository-wide, so a failure stops the run before any
        worktree has been removed rather than leaving the cleanup half done.
        A Git command the listing or the clearing is made of is reported the
        same way as a refusal by the store.

    """
    try:
        orphans = records.orphans()
    except (stack_record_ports.StackRecordError, GitCommandError, ValueError) as exc:
        _record_failure(
            "stack_record_sweep", mode, error_kind=stack_record_faults.refusal_kind(exc)
        )
        helpers._die(GIT_PLONK_PREFIX, f"listing the stack records failed: {exc}", 1)
    if not orphans:
        return (), ()
    swept = _swept(records, orphans, mode, dry_run=dry_run)
    preserved = set(swept)
    unrescuable = tuple(branch for branch in orphans if branch not in preserved)
    if not dry_run:
        _record_step("stack_record_sweep", "success", mode)
    return tuple(swept), unrescuable


def _prune_tombstones(
    records: stack_writes.StackRecordWriter,
    expire: str,
    mode: _PlonkMode,
    *,
    dry_run: bool,
) -> tuple[str, ...]:
    """Delete the tombstones written before ``expire``.

    Parameters
    ----------
    records : stack_writes.StackRecordWriter
        Store holding the tombstones.
    expire : str
        Retention window, already validated as a past instant.
    mode : _PlonkMode
        Cleanup mode, carried into the observability record.
    dry_run : bool
        When true, report the tombstones a prune would delete.

    Returns
    -------
    tuple[str, ...]
        The tombstones that were deleted, or would be.

    Raises
    ------
    SystemExit
        If a tombstone cannot be deleted, for the same reason the sweep stops
        the run: the record lifecycle is repository-wide, and a Git command
        the deletion is made of is caught the same way.

    """
    try:
        pruned = tuple(records.expired(expire) if dry_run else records.prune(expire))
    except (stack_record_ports.StackRecordError, GitCommandError, ValueError) as exc:
        _record_failure(
            "stack_record_prune", mode, error_kind=stack_record_faults.refusal_kind(exc)
        )
        helpers._die(GIT_PLONK_PREFIX, f"pruning tombstones failed: {exc}", 1)
    if not pruned:
        return ()
    if not dry_run:
        _record_step("stack_record_prune", "success", mode)
    return pruned


@dataclasses.dataclass(frozen=True, slots=True)
class _RecordSweep:
    """What the record lifecycle did before the first worktree was touched.

    Attributes
    ----------
    swept : tuple[str, ...]
        Names of the records the sweep cleared and whose tip it preserved.
    unrescuable : tuple[str, ...]
        Names of the records that could not be rescued.
    pruned : tuple[str, ...]
        Names of the tombstones the prune deleted.
    expire : str
        The retention window the run resolved, which the prune read.

    """

    swept: tuple[str, ...]
    unrescuable: tuple[str, ...]
    pruned: tuple[str, ...]
    expire: str


def _sweep_records(
    records: stack_writes.StackRecordWriter,
    mode: _PlonkMode,
    *,
    dry_run: bool,
) -> _RecordSweep:
    """Deal with the repository's records before any worktree is touched.

    The retention window is resolved first, because Git reads a date
    expression it cannot parse as *now*, so a window that cannot be read stops
    the run while the candidates are still whole. Sweeping here is also what
    keeps the removals that follow from orphaning anything, since each of them
    preserves its branch's tip before deleting it and clears its record after.

    Parameters
    ----------
    records : stack_writes.StackRecordWriter
        Store holding the records and the tombstones.
    mode : _PlonkMode
        Cleanup mode, carried into the observability record.
    dry_run : bool
        When true, report what the sweep would do without doing it.

    Returns
    -------
    _RecordSweep
        What the sweep cleared, what it could not rescue, what the prune
        deleted, and the window it pruned by.

    """
    expire = _configured_expiry(records)
    swept, unrescuable = _sweep_orphans(records, mode, dry_run=dry_run)
    pruned = _prune_tombstones(records, expire, mode, dry_run=dry_run)
    return _RecordSweep(swept, unrescuable, pruned, expire)


@dataclasses.dataclass(frozen=True, slots=True)
class _CleanupSurfaces:
    """The two Git surfaces a completed run cleans through.

    A run holds the adapter it removes worktrees and deletes branches with, and
    the store it reads and writes stack records through. Holding them together
    lets a run be driven over doubles without either surface reaching for the
    repository.
    """

    adapter: _GitPort
    records: stack_writes.StackRecordWriter


def _default_surfaces(context: _PlonkContext) -> _CleanupSurfaces:
    """Return the Git surfaces a run given none of its own cleans through."""
    return _CleanupSurfaces(
        adapter=_GitWorktreeAdapter(context.repo_home),
        records=stack_writes.GitStackRecordWriter(context.repo_home),
    )
