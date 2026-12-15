"""Where the parent's tip is, in the order the recovery procedure fixes.

:func:`git_donkey.wheresat_parents.parent` answers *which* pull request the
child is stacked on. This module answers the question that follows it: which
commit that parent's tip was, and which ref says so. The answer is what the
gates ask their ancestry questions about — whether the boundary is an ancestor
of the target, whether the candidate is an ancestor of the parent, whether the
child's commits are reachable from the parent head — so a run that finds no
head has gates it cannot apply and a boundary it cannot judge.

Three rungs, strongest first. A head the run already has wins: it was fetched
from the pull request the run identified, and seeking a tombstone below it
would be asking a weaker question after a stronger one was answered. Then the
tombstone ``git plonk`` wrote for the parent branch, which is the artefact that
survives the branch being deleted — the degradation this command exists for.
Then that branch's remote-tracking ref, which a parent that was never plonked
and a child whose record names no parent pull request usually still have,
because the branch was pushed somewhere before the child was stacked on it.

A record that names a ``refs/remotes/`` ref itself skips the tombstone rung and
reads that ref as the head: the value names a remote-tracking ref rather than a
local branch, so the tombstone keyed by a same-named local branch describes
another branch's death, and the ref the record did name is the parent's tip.

A rung that finds nothing falls through to the next one. A rung that hits a
fault stops the ladder and returns the reason, because "no tombstone" and "the
tombstone would not open" are different answers (INV-5). And no head with no
reason is the honest answer for a run whose child names no parent branch, whose
parent pull request named no head, and whose parent branch left neither a
tombstone nor a remote-tracking ref: absence is an answer, and only a question
that could not be put is a fault.

Nothing here decides whether the head it found is acceptable, and nothing here
reads or writes anything but Git and the stack record.
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git_donkey import stack_records, stack_store
from git_donkey.wheresat_errors import WheresatGraphError

if typ.TYPE_CHECKING:
    from git_donkey.wheresat_graph import WheresatGraph

_REMOTE_TRACKING_PREFIX: typ.Final = "refs/remotes/"
"""What a record stores when its parent was named by a remote-tracking ref."""


@dataclasses.dataclass(frozen=True, slots=True)
class ParentHead:
    """The parent's tip, and the ref the run read it from.

    Parameters
    ----------
    commit : str
        The parent's head commit, which is what the gates ask their ancestry
        questions about.
    ref : str | None
        The ref it was read from, when it was read from one. A fork point is
        read out of a reflog, so a head that arrived as a bare object ID has no
        fork-point question to ask about it.

    """

    commit: str
    ref: str | None


def parent_head(
    graph: WheresatGraph,
    records: stack_store.StackRecordReader,
    record: stack_records.RecordResult,
    fetched: ParentHead | None = None,
) -> tuple[ParentHead | None, str | None]:
    """Return the parent's tip, sought in the order the procedure fixes.

    Parameters
    ----------
    graph : WheresatGraph
        Read-only history questions.
    records : stack_store.StackRecordReader
        Read-only access to the tombstones ``git plonk`` left behind.
    record : stack_records.RecordResult
        The child's record, which names the parent branch the lower rungs are
        sought through.
    fetched : ParentHead | None, optional
        The head the run already has, which is the first rung when there is
        one.

    Returns
    -------
    tuple[ParentHead | None, str | None]
        The parent's head and the ref it was read from, or no head and the
        reason it could not be recovered.

    """
    if fetched is not None:
        return fetched, None
    recorded = _recorded_parent(record)
    if recorded is None:
        return None, None
    if recorded.startswith(_REMOTE_TRACKING_PREFIX):
        # The record named the remote-tracking ref itself, so that ref is the
        # parent's head and stays the answer below the fetched rung: no local
        # branch of that name is implied, and the tombstone keyed by one
        # describes a different branch's death.
        return _remote_tracked_head(graph, recorded)
    head, reason = _tombstoned_head(records, _branch_identity(recorded))
    if head is not None or reason is not None:
        return head, reason
    return _remote_tracked_head(graph, _branch_identity(recorded))


def _tombstoned_head(
    records: stack_store.StackRecordReader, branch: str
) -> tuple[ParentHead | None, str | None]:
    """Return the parent's tip as the tombstone ``git plonk`` left behind names it.

    Parameters
    ----------
    records : stack_store.StackRecordReader
        Read-only access to the tombstones.
    branch : str
        Parent branch the child's record names.

    Returns
    -------
    tuple[ParentHead | None, str | None]
        The head the tombstone names and the ref it was read from, or no head
        and the reason the tombstone could not be read. No head and no reason
        says the parent branch has no tombstone, which is an absence and not a
        fault: the ladder has a rung below this one to try.

    """
    try:
        commit = records.tombstone(branch)
    except (stack_store.StackRecordError, WheresatGraphError, ValueError) as exc:
        return None, f"the tombstone for {branch} could not be read: {exc}"
    if commit is None:
        return None, None
    return ParentHead(commit, stack_records.tombstone_ref_path(branch)), None


def _remote_tracked_head(
    graph: WheresatGraph, branch: str
) -> tuple[ParentHead | None, str | None]:
    """Return the parent's tip as the branch's remote-tracking ref names it.

    Parameters
    ----------
    graph : WheresatGraph
        Read-only history questions.
    branch : str
        Parent branch the child's record names.

    Returns
    -------
    tuple[ParentHead | None, str | None]
        The head the remote-tracking ref resolves to and the ref it was read
        from, or no head and the reason the ref could not be read. No head and
        no reason says the branch has no remote-tracking ref — a parent branch
        that was never pushed, or pushed from a checkout that never fetched it
        back.

    """
    try:
        ref = graph.remote_tracking_ref(branch)
        if ref is None:
            return None, None
        commit = graph.resolve(ref)
    except WheresatGraphError as exc:
        return None, f"the remote-tracking ref for {branch} could not be read: {exc}"
    return ParentHead(commit, ref), None


def parent_branch(record: stack_records.RecordResult) -> str | None:
    """Return the local parent branch the child's record names, when it names one.

    A record written after the parent was opened names a pull request instead,
    and a pull request is not a ref: nothing local says where that parent's tip
    was, so such a run has no parent head to offer the gates.

    A record that named a remote-tracking ref is answered with ``None`` too: the
    value names no local branch, and the ladder reads the ref it does name
    through :func:`_recorded_parent` rather than through this local name.

    Parameters
    ----------
    record : stack_records.RecordResult
        The child's record, as it was read.

    Returns
    -------
    str | None
        The parent branch name, or ``None`` when the record names none.

    """
    recorded = _recorded_parent(record)
    if recorded is None or recorded.startswith(_REMOTE_TRACKING_PREFIX):
        return None
    return _branch_identity(recorded)


def _recorded_parent(record: stack_records.RecordResult) -> str | None:
    """Return the parent ref value the child's record stores, if it names one.

    The value is returned as it was stored, because a ``refs/remotes/``
    spelling names the remote-tracking ref the parent's tip is read from and
    must not be reduced to a local branch name first.

    Parameters
    ----------
    record : stack_records.RecordResult
        The child's record, as it was read.

    Returns
    -------
    str | None
        The stored parent ref, or ``None`` when the record names no branch.

    """
    match record:
        case stack_records.StackRecord(
            parent=stack_records.StackParent(branch=str() as branch)
        ):
            return branch
    return None


def _branch_identity(parent: str) -> str:
    """Return the local branch name a record's stored parent ref names.

    A record written from a qualified base stores that ref spelling, because
    the value is the base **as it resolved**. The tombstone and the
    remote-tracking ref are both keyed by the branch's own name, so the
    ``refs/heads/`` prefix is stripped before either is looked up: without it,
    a parent recorded as ``refs/heads/topic`` would look under
    ``refs/stack-tombstones/refs/heads/topic`` and miss the tip ``git plonk``
    preserved for ``topic``.

    A ``refs/remotes/`` value is not a local branch, and a caller that reaches
    this with one is asking about a branch the value does not describe; the
    ladder reads such a value as the ref it names instead.

    Returns
    -------
    str
        The branch's own name, or the value unchanged when it names no local
        branch.

    """
    return parent.removeprefix("refs/heads/")
