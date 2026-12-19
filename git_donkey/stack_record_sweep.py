"""The record-lifecycle half of the writer: sweeping orphans and pruning tombstones.

These are the two repository-wide operations ``git plonk`` runs before it
touches a worktree. They are separate from the writes that create, refresh and
entomb one branch because they classify every branch's record rather than one,
and because each has a race of its own at its mutation boundary that the
per-branch writes do not have.

A sweep converts an orphaned record into a tombstone. It revalidates the
branch's head at the mutation boundary, because the orphan list is a claim about
a moment another command can overtake: a branch recreated between the listing
and the clear must keep the record that attests its own boundary. It preserves
a recorded tip only while no tombstone has appeared since it classified the
orphan, and it clears an orphan whose recorded tip Git has collected without
inventing a tombstone for a missing object. A tip it could not preserve — for
any reason other than a tombstone already standing — leaves the record in place
and is reported, because that record is then the tip's only remaining
reference.

A prune deletes tombstones past a retention window. It carries each tombstone's
generation from the age check to the deletion, so a tombstone rewritten in
between — a fresher tip that only that tombstone preserves — survives, while an
unchanged expired tombstone is still pruned.

Both take the record lock the writer holds around its mutations, so neither
interleaves with a create, a refresh, or the other.
"""

from __future__ import annotations

import contextlib
import enum
import typing as typ

from git import GitCommandError

from git_donkey import stack_record_faults, stack_record_ports

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey import stack_store, stack_writes

_ABSENT_STATUS: typ.Final = 1
"""What ``rev-parse --verify --quiet`` exits with when it confirms absence."""


class _SweepDisposition(enum.Enum):
    """What a sweep did to one orphan."""

    RESCUED = enum.auto()
    CLEARED = enum.auto()
    SKIPPED = enum.auto()


def sweep(
    writer: stack_writes.GitStackRecordWriter,
    orphans: cabc.Sequence[str],
) -> tuple[str, ...]:
    """Clear the records of branches that no longer exist.

    A record that still parses is converted into a tombstone naming the child
    tip it recorded, which is the strongest statement about the deleted branch
    that survives. A record that does not parse is cleared without inventing
    anything, and an orphan whose tombstone already exists keeps the tombstone
    it has, because a tip observed before the deletion is never replaced by one
    recorded earlier.

    Every orphan is read before the first record is cleared: the tips are taken
    under one configuration listing, so the run asks Git about the configuration
    once rather than once per name, and a name whose record cannot be read stops
    the sweep while the records are still whole. The head of every branch it
    clears is read again at the mutation boundary, under the same lock.

    Parameters
    ----------
    writer : stack_writes.GitStackRecordWriter
        Store the records and tombstones are read and written through.
    orphans : cabc.Sequence[str]
        Branch names to clear, as reported by ``orphans``. Names without a
        record are ignored, so a caller may pass a stale list.

    Returns
    -------
    tuple[str, ...]
        The orphans whose recorded tip is now preserved in a tombstone, whether
        this call wrote it or found it, in the order they were supplied.

    Raises
    ------
    ValueError
        If a branch name would be unsafe in a ref path.

    """
    return sweep_outcome(writer, orphans).rescued


def sweep_outcome(
    writer: stack_writes.GitStackRecordWriter,
    orphans: cabc.Sequence[str],
) -> stack_record_ports.SweepOutcome:
    """Clear orphan records and report each disposition separately.

    Parameters
    ----------
    writer : stack_writes.GitStackRecordWriter
        Store the records and tombstones are read and written through.
    orphans : cabc.Sequence[str]
        Branch names to clear, as reported by ``orphans``. Names without a
        record are ignored, so a caller may pass a stale list.

    Returns
    -------
    stack_record_ports.SweepOutcome
        The orphans whose tip is preserved, those cleared with no tip to
        preserve, and those left alone because their branch exists again.

    Raises
    ------
    ValueError
        If a branch name would be unsafe in a ref path.

    """
    with stack_record_faults.mutation_lock(writer.repo):
        with writer._one_configuration_listing():
            tips = tuple((branch, writer._orphan_tip(branch)) for branch in orphans)
        outcomes = [(branch, _sweep_one(writer, branch, tip)) for branch, tip in tips]
    return _outcome(outcomes)


def preview_outcome(
    writer: stack_store.GitStackRecordReader,
    orphans: cabc.Sequence[str],
) -> stack_record_ports.SweepOutcome:
    """Classify orphans as a sweep would, without writing anything.

    The read-only half of the sweep classifies each orphan by the same
    disposition check the sweep uses, including whether the recorded tip is
    available to preserve. A tip Git has collected is reported as cleared, so a
    dry run cannot promise a tombstone the sweep will not write.

    Parameters
    ----------
    writer : stack_store.GitStackRecordReader
        Store the records and tombstones are read through.
    orphans : cabc.Sequence[str]
        Branch names to classify, as reported by ``orphans``. Names without a
        record are ignored, so a caller may pass a stale list.

    Returns
    -------
    stack_record_ports.SweepOutcome
        The orphans whose tip a sweep would preserve, those it would clear with
        no tip to preserve, and no skipped names because the mutation-time
        branch recheck belongs to the sweep itself.

    Raises
    ------
    ValueError
        If a branch name would be unsafe in a ref path.

    """
    with writer._one_configuration_listing():
        outcomes = [
            (branch, _tip_disposition(writer, branch, writer._orphan_tip(branch)))
            for branch in orphans
        ]
    return _outcome(outcomes)


def _outcome(
    outcomes: cabc.Sequence[tuple[str, _SweepDisposition]],
) -> stack_record_ports.SweepOutcome:
    """Return the sweep outcome for a classification of each orphan."""
    return stack_record_ports.SweepOutcome(
        rescued=_branches_with(outcomes, _SweepDisposition.RESCUED),
        cleared=_branches_with(outcomes, _SweepDisposition.CLEARED),
        skipped=_branches_with(outcomes, _SweepDisposition.SKIPPED),
    )


def _branches_with(
    outcomes: cabc.Sequence[tuple[str, _SweepDisposition]],
    disposition: _SweepDisposition,
) -> tuple[str, ...]:
    """Return the branches a sweep left in ``disposition``."""
    return tuple(branch for branch, result in outcomes if result is disposition)


def prune(
    writer: stack_writes.GitStackRecordWriter,
    expire: str,
) -> tuple[str, ...]:
    """Delete tombstones written before ``expire``.

    The age of a tombstone is the time in its own reflog, which is why every
    tombstone write creates one. A tombstone whose age cannot be read is kept,
    so an unreadable timestamp never shortens a parent's life. Git parses
    ``expire`` with its own date grammar, in which an unparsable expression
    means "now"; callers that accept the value from configuration should check
    it first.

    Parameters
    ----------
    writer : stack_writes.GitStackRecordWriter
        Store the tombstones are read and deleted through.
    expire : str
        A Git date expression, such as ``90.days.ago``. Tombstones older than
        it are deleted.

    Returns
    -------
    tuple[str, ...]
        The branches whose tombstones were deleted, in sorted order.

    Raises
    ------
    ValueError
        If ``expire`` is empty or Git reports no cutoff for it.

    """
    with stack_record_faults.mutation_lock(writer.repo):
        classified = writer._expired_generations(expire)
        deleted = [
            branch
            for branch, ref, tip in classified
            if _delete_ref_if_present(writer, ref, expected_old=tip)
        ]
        return tuple(sorted(set(deleted)))


def _sweep_one(
    writer: stack_writes.GitStackRecordWriter,
    branch: str,
    tip: str | None,
) -> _SweepDisposition:
    """Clear one orphan's record and report what happened to it.

    The tip is the one the sweep already read for ``branch``, so this call
    writes rather than reads the record. The one thing it does read again is the
    branch itself, because the sweep's list is a claim about a moment that
    another command can overtake: a branch recreated between the listing and
    this call would otherwise have its record cleared and a tombstone written
    for a name that is live again.

    Parameters
    ----------
    writer : stack_writes.GitStackRecordWriter
        Store the record is cleared through.
    branch : str
        Branch whose record is cleared.
    tip : str | None
        The tip the sweep read for ``branch``, or ``None`` when its record
        carried none.

    Returns
    -------
    _SweepDisposition
        Whether the tip was rescued into a tombstone, the record was cleared
        with no tip to preserve, or the branch was left alone because it exists
        again.

    Raises
    ------
    stack_record_ports.StackRecordError
        If the tip could not be preserved and no tombstone stands, which leaves
        the record, and the tip it alone names, in place for a later run.
    ValueError
        If the branch name would be unsafe in a ref path.

    """
    if writer.branch_tip(branch) is not None:
        # Recreated after the sweep classified it: a live branch keeps the
        # record that attests its own boundary, whatever the stale list said, so
        # nothing is written and nothing is cleared.
        return _SweepDisposition.SKIPPED
    if _tip_disposition(writer, branch, tip) is _SweepDisposition.CLEARED:
        writer.clear_record(branch)
        return _SweepDisposition.CLEARED
    if tip is not None and writer.tombstone(branch) is None:
        _write_create_only_tombstone(writer, branch, tip)
        if writer.tombstone(branch) is None:
            # The create-only write was refused and no tombstone appeared, so
            # this branch's record holds the only reference to the tip. Clearing
            # it would destroy that reference while claiming a tombstone stands,
            # so the record is left for a later run and the fault is reported.
            msg = (
                f"the tombstone of {branch!r} could not be written, so the "
                "record that names its tip is left as it is"
            )
            raise stack_record_ports.StackRecordError(msg)
    writer.clear_record(branch)
    return _SweepDisposition.RESCUED


def _tip_disposition(
    writer: stack_store.GitStackRecordReader,
    branch: str,
    tip: str | None,
) -> _SweepDisposition:
    """Classify an orphan from its recorded tip without writing."""
    if tip is None:
        return _SweepDisposition.CLEARED
    if writer.tombstone(branch) is not None:
        return _SweepDisposition.RESCUED
    if not _commit_tip(writer, branch, tip):
        # The recorded tip has been collected, so there is no commit to
        # preserve. Clearing the record is still the repair the sweep exists
        # for, but no tombstone is invented for a missing object.
        return _SweepDisposition.CLEARED
    return _SweepDisposition.RESCUED


def _write_create_only_tombstone(
    writer: stack_writes.GitStackRecordWriter,
    branch: str,
    tip: str,
) -> None:
    """Write the tombstone only while none has appeared since classification.

    A tombstone written after the sweep classified the orphan names a tip
    observed later than the one this sweep read, so it is the stronger evidence
    and is kept rather than replaced. The expected-old value makes Git refuse in
    that case, and the caller weighs the refusal against what actually stands;
    every other refusal is left for the caller to report, which is why nothing
    is suppressed here.
    """
    with contextlib.suppress(stack_record_ports.StackRecordError):
        writer._preserve_tip(branch, tip, expected_old="")


def _commit_tip(
    writer: stack_store.GitStackRecordReader,
    branch: str,
    tip: str,
) -> bool:
    """Return whether ``tip`` still resolves to a commit in this repository.

    A record's anchor keeps the boundary alive, not the tip it recorded, so
    ``git gc`` can collect that tip after the branch that named it is gone. The
    check is made before a tombstone is written, because a tombstone is the only
    record the tip would then have and writing one for a missing object both
    fails and stops the sweep at a record it could not mop up.

    Parameters
    ----------
    writer : stack_store.GitStackRecordReader
        Store whose repository the object is looked for in.
    branch : str
        Branch the tip was recorded for, used only in the refusal message.
    tip : str
        Object ID the record names as the tip it observed.

    Returns
    -------
    bool
        Whether the object is present and is a commit.

    Raises
    ------
    stack_record_ports.StackRecordError
        If Git could not answer for a reason other than the object being
        missing, which is a repository this call cannot reason about rather
        than one it may clear.

    """
    status, _, stderr = writer.repo.git.rev_parse(
        "--verify",
        "--quiet",
        "--end-of-options",
        f"{tip}^{{commit}}",
        with_extended_output=True,
        with_exceptions=False,
    )
    if status == 0:
        return True
    if status == _ABSENT_STATUS and not str(stderr).strip():
        return False
    lines = [line for line in str(stderr).splitlines() if line.strip()]
    detail = lines[0] if lines else f"git exited with status {status}"
    msg = f"cannot read the recorded tip of {branch!r}: {detail}"
    raise stack_record_ports.StackRecordError(msg)


def _delete_ref_if_present(
    writer: stack_writes.GitStackRecordWriter,
    ref: str,
    *,
    expected_old: str,
) -> bool:
    """Delete ``ref`` only while it still holds ``expected_old``.

    A prune classifies tombstones by their age and then deletes them, and
    another operation can replace a tombstone with a fresher tip in between.
    Binding the deletion to the tip that was classified leaves the new tombstone
    alone: the tip it names would otherwise be lost, because the tombstone is
    its only record.

    Parameters
    ----------
    writer : stack_writes.GitStackRecordWriter
        Store whose repository the ref belongs to.
    ref : str
        Full ref path to delete.
    expected_old : str
        Object ID the ref held when it was classified.

    Returns
    -------
    bool
        Whether this call deleted the ref. ``False`` means it was already gone
        or had been rewritten, and either is left as it is.

    Raises
    ------
    stack_record_ports.StackRecordError
        If Git refuses the deletion for a reason other than the ref having
        moved or gone.

    """
    try:
        writer.repo.git.update_ref("-d", ref, expected_old)
    except GitCommandError as exc:
        # A ref that moved or went exits with the same status an unusable lock
        # does. Read the ref's current state instead of matching Git's message,
        # so a tombstone another writer deleted or replaced is skipped while a
        # refusal that left the classified tip in place is still reported.
        try:
            current = writer._ref_value(ref)
        except GitCommandError as read_exc:
            msg = (
                f"cannot read {ref!r} after refusing its deletion: "
                f"{stack_record_faults.git_failure(read_exc)}"
            )
            raise stack_record_ports.StackRecordError(msg) from read_exc
        if current != expected_old:
            return False
        msg = f"cannot delete {ref!r}: {stack_record_faults.git_failure(exc)}"
        raise stack_record_ports.StackRecordError(msg) from exc
    return True
