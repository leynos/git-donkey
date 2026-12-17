"""Unit tests for the parent-head ladder's branch identity and its rungs.

The tombstone and the remote-tracking ref are keyed by a branch's own name, so
the identity the ladder searches by is derived from the record rather than used
as stored. A record may also name a remote-tracking ref outright, and that
spelling names no local branch: its tip is read from the ref it names, and the
tombstone keyed by a same-named local branch is not consulted, because a
remote-tracking ref does not say that branch ever existed here.

The rungs are exercised through the ladder rather than one at a time, because
what matters is which rung answers and which is skipped. The fetch and the
cache are covered in ``test_wheresat_parent_head``, the ref the ladder finds in
a real repository in ``test_wheresat_remote_tracking_ref``, and the gates a
recovered head is weighed against in the policy suites.
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git_donkey import (
    stack_record_git,
    stack_record_ports,
    stack_records,
    wheresat_graph,
    wheresat_heads,
)
from git_donkey.wheresat_errors import WheresatGraphError


@dataclasses.dataclass(frozen=True, slots=True)
class _Graph:
    """A graph that names the refs it was given and resolves them to their tips.

    ``WheresatGraph`` is a protocol of fourteen reads, and this double answers
    the two the ladder's remote-tracking rung puts: the ref a branch name or a
    full ref path names, and the commit that ref resolves to. Its
    ``remote_tracking_ref`` answers an exact name only, which is the answer the
    real port gives first for a full ref path.

    Parameters
    ----------
    tips : dict[str, str]
        One tip per ref this graph knows, keyed by the ref's own name.
    fault : str | None
        The fault both reads raise, or ``None`` to answer.

    """

    tips: dict[str, str]
    fault: str | None = None

    def remote_tracking_ref(self, branch: str) -> str | None:
        """Return ``branch`` when it names one of the configured refs."""
        if self.fault is not None:
            raise WheresatGraphError(self.fault)
        return branch if branch in self.tips else None

    def resolve(self, rev: str) -> str:
        """Return the tip ``rev`` names."""
        if self.fault is not None:
            raise WheresatGraphError(self.fault)
        return self.tips[rev]


@dataclasses.dataclass(frozen=True, slots=True)
class _Records:
    """A record reader that knows only the tombstones it was given.

    ``StackRecordReader`` is a protocol of six reads, and the ladder's tombstone
    rung puts one of them. The others are reached only through the cast at the
    call site, which is what makes the omissions a deliberate answer rather than
    a double grown until it stopped complaining.

    Parameters
    ----------
    tombstones : dict[str, str]
        One preserved tip per local branch, keyed by the branch's own name.
    fault : str | None
        The fault the tombstone read raises, or ``None`` to answer.

    """

    tombstones: dict[str, str]
    fault: str | None = None

    def tombstone(self, branch: str) -> str | None:
        """Return the tip preserved for ``branch``, or report the configured fault.

        Returns
        -------
        str | None
            The preserved tip, or ``None`` when this double has none for the
            branch.

        Raises
        ------
        stack_record_ports.StackRecordError
            If a fault was configured, which is how a case pins what the ladder
            does with a tombstone it could not read.

        """
        if self.fault is not None:
            raise stack_record_ports.StackRecordError(self.fault)
        return self.tombstones.get(branch)


def _record(parent: str) -> stack_records.StackRecord:
    """Return a child's record naming ``parent`` as its stack parent."""
    return stack_records.StackRecord(
        branch="child",
        parent=stack_records.StackParent(branch=parent, pull_request=None),
        base="0" * 40,
        recorded_from="0" * 40,
        evidence=stack_records.EVIDENCE_BIRTH,
    )


def _head(
    graph: _Graph,
    records: _Records,
    parent: str,
) -> tuple[wheresat_heads.ParentHead | None, str | None]:
    """Return what the ladder makes of a child whose record names ``parent``."""
    return wheresat_heads.parent_head(
        # The double answers only the two reads this ladder's lower rungs put.
        typ.cast("wheresat_graph.WheresatGraph", graph),
        typ.cast("stack_record_ports.StackRecordReader", records),
        _record(parent),
    )


def test_a_qualified_parent_ref_searches_by_the_branch_it_qualifies() -> None:
    """A record storing ``refs/heads/topic`` searches as the branch ``topic``.

    The tombstone and the remote-tracking ref are keyed by the branch's own
    name, so a record that stored a qualified spelling would look under
    ``refs/stack-tombstones/refs/heads/topic`` and miss the tip ``git plonk``
    preserved for ``topic``. The stored spelling is kept; only the identity the
    ladder searches by is derived from it.
    """
    tip = "6" * 40

    head, _ = _head(_Graph({}), _Records({"topic": tip}), "refs/heads/topic")

    assert head == wheresat_heads.ParentHead(
        tip, stack_record_git.tombstone_ref_path("topic")
    ), "the tip is found under the branch's own name, not the qualified one"


def test_a_plain_parent_ref_searches_by_itself() -> None:
    """A record naming a bare branch is not rewritten before it is searched."""
    tip = "7" * 40

    head, _ = _head(_Graph({}), _Records({"topic": tip}), "topic")

    assert head == wheresat_heads.ParentHead(
        tip, stack_record_git.tombstone_ref_path("topic")
    ), "a bare branch name is already the identity"


def test_a_remote_qualified_parent_does_not_select_an_unrelated_local_branch() -> None:
    """A remote-qualified parent must not resolve to a same-named local branch.

    ``refs/remotes/origin/topic`` names a remote-tracking ref, not the local
    branch ``topic``, so the tombstone kept for a local branch of that name
    describes some other branch's death and is not the record's parent.
    """
    unrelated = "8" * 40

    head, reason = _head(
        _Graph({}), _Records({"topic": unrelated}), "refs/remotes/origin/topic"
    )

    assert head is None, "the local branch's tombstone is not this record's parent"
    assert reason is None, "and skipping it is an absence rather than a fault"


def test_a_recorded_remote_tracking_parent_supplies_its_own_tip() -> None:
    """A record naming a remote-tracking ref names the parent's head itself.

    Nothing else has to be fetched for the gates to ask about this parent: the
    ref the record names is the one the run reads, and its tip is the head.
    Dropping the record because it names no local branch would leave the gates
    inapplicable while a usable head was sitting in the repository.
    """
    recorded = "refs/remotes/origin/topic"
    tip = "1" * 40

    head, reason = _head(_Graph({recorded: tip}), _Records({}), recorded)

    assert head == wheresat_heads.ParentHead(tip, recorded), (
        "the tip comes from the ref the record named, and the ref is reported"
    )
    assert reason is None, "a head that was found reports no fault"


def test_a_recorded_remote_tracking_parent_does_not_read_the_local_tombstone() -> None:
    """A remote-tracking spelling is not a local branch, so its tombstone is skipped.

    ``refs/remotes/origin/topic`` does not say a local branch ``topic`` ever
    existed, so the tombstone keyed by that name describes some other branch's
    death. Reading it would report a commit the record never named.
    """
    recorded = "refs/remotes/origin/topic"
    remote_tip = "2" * 40
    unrelated = "3" * 40

    head, reason = _head(
        _Graph({recorded: remote_tip}),
        _Records({"topic": unrelated}),
        recorded,
    )

    assert head == wheresat_heads.ParentHead(remote_tip, recorded), (
        "the recorded ref's tip is the head, not the local branch's tombstone"
    )
    assert reason is None, "and the skipped tombstone is not a fault"


def test_an_absent_recorded_remote_tracking_ref_is_an_absence() -> None:
    """A recorded ref this clone never fetched is no head and no fault.

    The record names a ref, and a repository that has not fetched it cannot
    answer where the parent's tip was. That is the same absence a branch nobody
    pushed has, not a question Git refused to put.
    """
    head, reason = _head(
        _Graph({}),
        _Records({"topic": "3" * 40}),
        "refs/remotes/origin/topic",
    )

    assert head is None, "no ref names a tip, so there is no head to offer"
    assert reason is None, "and a ref that is simply absent is not a fault"


def test_a_recorded_remote_tracking_parent_that_cannot_be_read_is_a_fault() -> None:
    """A read that fails is reported, never handed back as an absence (INV-5)."""
    recorded = "refs/remotes/origin/topic"

    head, reason = _head(
        _Graph({}, fault="the ref would not open"),
        _Records({}),
        recorded,
    )

    assert head is None, "a fault offers no head"
    assert reason is not None, "a fault is reported rather than swallowed"
    assert recorded in reason, (
        f"and the reason names the ref that could not be read, got: {reason!r}"
    )


def test_a_tombstone_that_cannot_be_read_stops_the_ladder() -> None:
    """A tombstone read that faults is reported rather than fallen through.

    "No tombstone" and "the tombstone would not open" are different answers
    (INV-5): the first falls through to the remote-tracking rung, and the second
    must not, because a ref that could not be read is a question this run could
    not put rather than an absence it can report.
    """
    local = "refs/heads/topic"
    remote_tip = "5" * 40

    head, reason = _head(
        _Graph({"refs/remotes/origin/topic": remote_tip}),
        _Records({}, fault="the tombstone would not open"),
        local,
    )

    assert head is None, "a fault offers no head, even when a lower rung could"
    assert reason is not None, "and the fault is reported"
    assert "the tombstone would not open" in reason, (
        f"the reason carries Git's own explanation, got: {reason!r}"
    )


def test_a_local_parent_still_reads_its_tombstone() -> None:
    """The local-branch rung is unchanged by the remote-tracking spelling above."""
    tip = "4" * 40

    head, reason = _head(_Graph({}), _Records({"topic": tip}), "refs/heads/topic")

    assert head == wheresat_heads.ParentHead(
        tip, stack_record_git.tombstone_ref_path("topic")
    ), "a local parent's head still comes from the tombstone git plonk wrote"
    assert reason is None, "and a tombstone that was read reports no fault"
