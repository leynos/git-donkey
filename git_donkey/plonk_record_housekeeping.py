"""The repository-wide record housekeeping a completed plonk sweep performs.

Before any worktree is removed, hard mode resolves the retention window,
sweeps records orphaned by a plain ``git branch -d``, and prunes stale
tombstones. That work is repository-wide rather than per candidate, so it lives
apart from the branch and worktree removals in :mod:`git_donkey.plonk_cleanup`.
A window that cannot be read stops the run while the candidates are still
whole.
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git import GitCommandError

from git_donkey import helpers, stack_record_faults, stack_record_ports, stack_writes
from git_donkey.plonk_records import GIT_PLONK_PREFIX, _PlonkMode
from git_donkey.plonk_workflow import _record_failure, _record_step

if typ.TYPE_CHECKING:
    import collections.abc as cabc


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
) -> stack_record_ports.SweepOutcome:
    """Return the dispositions a sweep reports, or stop before it writes.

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
    stack_record_ports.SweepOutcome
        The orphans whose tip a sweep rescues, those cleared with no tip, and
        those a real sweep skipped because their branch exists again.

    Raises
    ------
    SystemExit
        If a record cannot be read or cleared, whether the store refused the
        read or Git refused a command the read was made of.

    """
    try:
        if dry_run:
            rescued = records.rescuable(orphans)
            preserved = set(rescued)
            cleared = tuple(branch for branch in orphans if branch not in preserved)
            return stack_record_ports.SweepOutcome(
                rescued=tuple(rescued), cleared=cleared
            )
        return records.sweep_outcome(orphans)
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
    outcome = _swept(records, orphans, mode, dry_run=dry_run)
    if not dry_run:
        _record_step("stack_record_sweep", "success", mode)
    return outcome.rescued, outcome.cleared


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
