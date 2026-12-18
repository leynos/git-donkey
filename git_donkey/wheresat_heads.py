"""Where the parent's tip is, in the order the recovery procedure fixes.

:func:`git_donkey.wheresat_parents.parent` answers *which* pull request the
child is stacked on. This module answers the question that follows it: which
commit that parent's tip was, and which ref says so. The answer is what the
gates ask their ancestry questions about — whether the boundary is an ancestor
of the target, whether the candidate is an ancestor of the parent, whether the
child's commits are reachable from the parent head — so a run that finds no
head has gates it cannot apply and a boundary it cannot judge.

A head the run already fetched wins: it came from the parent pull request the
run identified, so no local rung is consulted. Otherwise the parent branch's
live local ref, its remote-tracking ref, and every tombstone preserved for it
are gathered as candidates. They are ordered strongest first — live branch,
remote-tracking ref, then primary tombstone and retained generations — and when
more than one exists, every candidate whose history contains the child's
recorded boundary is kept. If those compatible candidates are all one commit, or
form one ancestry line so that exactly one tip is not an ancestor of another,
that deepest tip answers. Divergent compatible tips share the child's boundary
but cannot tell which incarnation the child inherited, and a comparison Git
cannot answer could hide such a divergent incarnation; in either case the ladder
reports the ambiguity as a fault rather than guessing one and letting the gates
reason from the wrong parent head. A rewritten parent whose candidates all fail
that ancestry question falls back to the first candidate so the parent-history
gate can still refute it.

A record that names a ``refs/remotes/`` ref itself skips the local and tombstone
rungs and reads that ref as the head: the value names a remote-tracking ref
rather than a local branch, so a tombstone keyed by a same-named local branch
describes another branch's death, and the ref the record did name is the
parent's tip.

A rung that finds nothing falls through to the next one, but every local source
is read before a candidate is chosen. A rung that hits a fault stops the ladder
and returns the reason, because "no tombstone" and "the tombstone would not
open" are different answers (INV-5). And no head with no reason is the honest
answer for a run whose child names no parent branch, whose parent pull request
named no head, and whose parent branch left no live ref, remote-tracking ref,
or tombstone: absence is an answer, and only a question that could not be put
is a fault.

Nothing here decides whether the head it found is acceptable, and nothing here
reads or writes anything but Git and the stack record.
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git_donkey import stack_record_ports, stack_records
from git_donkey.wheresat_errors import WheresatGraphError
from git_donkey.wheresat_records import Ancestry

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


@dataclasses.dataclass(frozen=True, slots=True)
class _ParentIdentity:
    """How a child's record names the parent the lower rungs search by.

    Parameters
    ----------
    spelling : str
        The name the rungs search by: a local branch's own name, or the full
        ref path a record stored for a remote-tracking ref.
    is_remote_tracking : bool
        Whether ``spelling`` is a remote-tracking ref path rather than a local
        branch's name, which is what decides whether the local and tombstone
        rungs are skipped.
    base : str
        The child's recorded boundary, which an incarnation of the parent must
        descend from to be the parent head the child was stacked on.

    """

    spelling: str
    is_remote_tracking: bool
    base: str


def parent_head(
    graph: WheresatGraph,
    records: stack_record_ports.StackRecordReader,
    record: stack_records.RecordResult,
    fetched: ParentHead | None = None,
) -> tuple[ParentHead | None, str | None]:
    """Return the parent's tip, choosing the incarnation the child inherits.

    Parameters
    ----------
    graph : WheresatGraph
        Read-only history questions.
    records : stack_record_ports.StackRecordReader
        Read-only access to the branch, tombstones, and remote-tracking refs.
    record : stack_records.RecordResult
        The child's record, which names the parent branch the lower rungs are
        sought through and carries the boundary that tells a reused parent's
        incarnations apart.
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
    identity = _parent_identity(record)
    if identity is None:
        return None, None
    if identity.is_remote_tracking:
        # The record named the remote-tracking ref itself, so that ref is the
        # parent's head and stays the answer below the fetched rung: no local
        # branch of that name is implied, and the tombstone keyed by one
        # describes a different branch's death.
        return _remote_tracked_head(graph, identity.spelling)
    candidates, reason = _local_candidates(graph, records, identity.spelling)
    if reason is not None:
        return None, reason
    return _select_incarnation(graph, identity, candidates)


def _local_candidates(
    graph: WheresatGraph,
    records: stack_record_ports.StackRecordReader,
    branch: str,
) -> tuple[tuple[ParentHead, ...], str | None]:
    """Return every local candidate for ``branch``'s parent head, in order.

    The live branch comes first because it names the current incarnation, then
    the remote-tracking ref, then each preserved tombstone with the primary
    first. Every read runs even when an earlier candidate exists, because a
    fault in a lower source means the evidence set is incomplete and must stop
    the ladder (INV-5).

    Parameters
    ----------
    graph : WheresatGraph
        Read-only history questions.
    records : stack_record_ports.StackRecordReader
        Read-only access to the branch and tombstones.
    branch : str
        Parent branch the child's record names.

    Returns
    -------
    tuple[tuple[ParentHead, ...], str | None]
        The candidates in precedence order and the fault that stopped the
        ladder, when one did.

    """
    candidates: list[ParentHead] = []
    try:
        tip = records.branch_tip(branch)
    except (
        stack_record_ports.StackRecordError,
        WheresatGraphError,
        ValueError,
    ) as exc:
        return (), f"the live branch for {branch} could not be read: {exc}"
    if tip is not None:
        candidates.append(ParentHead(tip, f"refs/heads/{branch}"))
    remote, reason = _remote_tracked_head(graph, branch)
    if reason is not None:
        return (), reason
    if remote is not None:
        candidates.append(remote)
    tombstones, reason = _tombstoned_heads(records, branch)
    if reason is not None:
        return (), reason
    candidates.extend(tombstones)
    return tuple(candidates), None


def _select_incarnation(
    graph: WheresatGraph,
    identity: _ParentIdentity,
    candidates: tuple[ParentHead, ...],
) -> tuple[ParentHead | None, str | None]:
    """Choose the candidate whose history contains the child's boundary.

    A single candidate is returned without asking Git an ancestry question, so
    a lone rewritten or absent parent keeps its existing answer and gate
    outcome. When several exist, every candidate that descends from the child's
    recorded base is kept. Compatible candidates that point at one commit, or
    that lie on one ancestry line, are reduced to their deepest tip. Divergent
    compatible tips leave the incarnation undecidable and are reported as a
    fault; if none is compatible, the first candidate is kept so the
    parent-history gate still sees the rewritten parent and refuses the
    candidate instead of the ladder reporting no head.

    Parameters
    ----------
    graph : WheresatGraph
        Read-only history questions.
    identity : _ParentIdentity
        The parent branch and the child boundary that tells incarnations
        apart.
    candidates : tuple[ParentHead, ...]
        Candidates in precedence order.

    Returns
    -------
    tuple[ParentHead | None, str | None]
        The chosen head, or no head and the reason comparing candidates
        failed or left the incarnation ambiguous.

    """
    if not candidates:
        return None, None
    if len(candidates) == 1:
        return candidates[0], None
    compatible, reason = _compatible_candidates(graph, identity, candidates)
    if reason is not None:
        return None, reason
    return _deepest_compatible(graph, identity, compatible, fallback=candidates[0])


def _ancestry_relation(
    graph: WheresatGraph,
    ancestor: str,
    descendant: str,
    *,
    failure: str,
) -> tuple[Ancestry | None, str | None]:
    """Return one ancestry answer, or the wording for a graph fault."""
    try:
        return graph.is_ancestor(ancestor, descendant), None
    except WheresatGraphError as exc:
        return None, f"{failure}: {exc}"


def _compatible_candidates(
    graph: WheresatGraph,
    identity: _ParentIdentity,
    candidates: tuple[ParentHead, ...],
) -> tuple[tuple[ParentHead, ...], str | None]:
    """Return the candidates whose history contains the child's boundary."""
    compatible: list[ParentHead] = []
    for candidate in candidates:
        observed, reason = _ancestry_relation(
            graph,
            identity.base,
            candidate.commit,
            failure=(
                f"the parent head for {identity.spelling} could not be compared "
                "with the child boundary"
            ),
        )
        if reason is not None:
            return (), reason
        if observed is Ancestry.UNKNOWN:
            return (), (
                f"the parent head for {identity.spelling} is ambiguous: "
                "its compatibility with the child boundary could not be established"
            )
        if observed is Ancestry.ANCESTOR:
            compatible.append(candidate)
    return tuple(compatible), None


def _older_than_any(
    graph: WheresatGraph,
    identity: _ParentIdentity,
    candidate: ParentHead,
    tips: tuple[ParentHead, ...],
) -> tuple[bool, str | None]:
    """Return whether another compatible tip descends from ``candidate``."""
    for other in tips:
        if other.commit == candidate.commit:
            continue
        observed, reason = _ancestry_relation(
            graph,
            candidate.commit,
            other.commit,
            failure=(
                f"could not compare the parent incarnations of {identity.spelling}"
            ),
        )
        if reason is not None:
            return False, reason
        if observed is Ancestry.UNKNOWN:
            reason = (
                f"the parent head for {identity.spelling} is ambiguous: "
                "the order of its compatible incarnations could not be "
                "established"
            )
            return False, reason
        if observed is Ancestry.ANCESTOR:
            return True, None
    return False, None


def _older_tips(
    graph: WheresatGraph,
    identity: _ParentIdentity,
    tips: tuple[ParentHead, ...],
) -> tuple[frozenset[str], str | None]:
    """Return the tips that another compatible tip descends from."""
    older: set[str] = set()
    for candidate in tips:
        is_older, reason = _older_than_any(graph, identity, candidate, tips)
        if reason is not None:
            return frozenset(), reason
        if is_older:
            older.add(candidate.commit)
    return frozenset(older), None


def _distinct_tips(compatible: tuple[ParentHead, ...]) -> tuple[ParentHead, ...]:
    """Return compatible candidates with duplicate commits collapsed."""
    distinct: dict[str, ParentHead] = {}
    for candidate in compatible:
        distinct.setdefault(candidate.commit, candidate)
    return tuple(distinct.values())


def _deepest_compatible(
    graph: WheresatGraph,
    identity: _ParentIdentity,
    compatible: tuple[ParentHead, ...],
    *,
    fallback: ParentHead,
) -> tuple[ParentHead | None, str | None]:
    """Return the deepest of compatible candidates, or report an ambiguity."""
    if not compatible:
        return fallback, None
    tips = _distinct_tips(compatible)
    if len(tips) == 1:
        return tips[0], None
    older, reason = _older_tips(graph, identity, tips)
    if reason is not None:
        return None, reason
    leaves = [candidate for candidate in tips if candidate.commit not in older]
    if len(leaves) == 1:
        return leaves[0], None
    reason = (
        f"the parent head for {identity.spelling} is ambiguous: the child "
        f"boundary is contained in {len(leaves)} divergent incarnations"
    )
    return None, reason


def _tombstoned_heads(
    records: stack_record_ports.StackRecordReader, branch: str
) -> tuple[tuple[ParentHead, ...], str | None]:
    """Return every preserved tip for ``branch`` in precedence order.

    Parameters
    ----------
    records : stack_record_ports.StackRecordReader
        Read-only access to the tombstones.
    branch : str
        Parent branch the child's record names.

    Returns
    -------
    tuple[tuple[ParentHead, ...], str | None]
        The primary tombstone first, then any retained generations, or no
        candidates and the reason the tombstones could not be read. No
        candidates and no reason says the parent branch has no tombstone.

    """
    try:
        entries = records.tombstones(branch)
    except (stack_record_ports.StackRecordError, WheresatGraphError, ValueError) as exc:
        return (), f"the tombstone for {branch} could not be read: {exc}"
    return tuple(ParentHead(commit, ref) for ref, commit in entries), None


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


def _parent_identity(record: stack_records.RecordResult) -> _ParentIdentity | None:
    """Return how the child's record names its parent, when it names one.

    A record written after the parent was opened names a pull request instead,
    and a pull request is not a ref: nothing local says where that parent's tip
    was, so such a run has no parent head to offer the gates.

    A record written from a qualified base stores that ref spelling, because the
    value is the base **as it resolved**. The tombstone and the remote-tracking
    ref are both keyed by the branch's own name, so the ``refs/heads/`` prefix
    is stripped before either is looked up: without it, a parent recorded as
    ``refs/heads/topic`` would look under
    ``refs/stack-tombstones/refs/heads/topic`` and miss the tip ``git plonk``
    preserved for ``topic``. A ``refs/remotes/`` value keeps its full spelling,
    because it is the ref the parent's tip is read from rather than a local
    branch's name.

    Parameters
    ----------
    record : stack_records.RecordResult
        The child's record, as it was read.

    Returns
    -------
    _ParentIdentity | None
        The spelling to search by and whether it names a remote-tracking ref, or
        ``None`` when the record names no parent branch.

    """
    match record:
        case stack_records.StackRecord(
            parent=stack_records.StackParent(branch=str() as branch),
            base=str() as base,
        ):
            pass
        case _:
            return None
    if branch.startswith(_REMOTE_TRACKING_PREFIX):
        return _ParentIdentity(branch, is_remote_tracking=True, base=base)
    return _ParentIdentity(
        branch.removeprefix("refs/heads/"), is_remote_tracking=False, base=base
    )
