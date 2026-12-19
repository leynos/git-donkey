"""Unit tests for the parent-head ladder's branch identity and its rungs.

The live branch, the remote-tracking ref, and the tombstones are keyed by a
branch's own name, so the identity the ladder searches by is derived from the
record rather than used as stored. A record may also name a remote-tracking ref
outright, and that spelling names no local branch: its tip is read from the ref
it names, and the tombstone keyed by a same-named local branch is not consulted,
because a remote-tracking ref does not say that branch ever existed here. When
several local candidates exist, the test double's ancestry relation decides
which incarnation the child's recorded boundary selects.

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
    wheresat_heads,
    wheresat_ports,
)
from git_donkey.stack_record_ports import RefName
from git_donkey.wheresat_errors import WheresatGraphError
from git_donkey.wheresat_records import Ancestry


@dataclasses.dataclass(frozen=True, slots=True)
class _Graph:
    """A graph that names the refs it was given and resolves them to their tips.

    ``WheresatGraph`` is a protocol of fifteen reads, and this double answers
    the three the ladder's local rungs put: the ref a branch name or a full
    ref path names, the commit that ref resolves to, and the ancestry question
    that distinguishes a reused parent's incarnations. Its
    ``remote_tracking_ref`` answers an exact ref path first and otherwise
    composes ``refs/remotes/origin/<branch>``, which is the shape the real port
    answers for a pushed branch.

    Parameters
    ----------
    tips : dict[str, str]
        One tip per ref this graph knows, keyed by the ref's own name.
    fault : str | None
        The fault the ref reads raise, or ``None`` to answer.
    ancestors : frozenset[tuple[str, str]]
        Pairs ``(ancestor, descendant)`` for which the ancestry question answers
        yes; a pair not listed answers no.
    unknown : frozenset[tuple[str, str]]
        Pairs for which the ancestry question could not tell.
    ancestry_fault : str | None
        The fault the ancestry question raises, or ``None`` to answer.

    """

    tips: dict[str, str]
    fault: str | None = None
    ancestors: frozenset[tuple[str, str]] = frozenset()
    unknown: frozenset[tuple[str, str]] = frozenset()
    ancestry_fault: str | None = None

    @staticmethod
    def local_branch_ref(branch: str) -> str:
        """Return the full local ref path for ``branch``."""
        return f"refs/heads/{branch}"

    def remote_tracking_ref(self, branch: str) -> str | None:
        """Return ``branch`` when it names one of the configured refs."""
        if self.fault is not None:
            raise WheresatGraphError(self.fault)
        if branch in self.tips:
            return branch
        composed = f"refs/remotes/origin/{branch}"
        return composed if composed in self.tips else None

    def resolve(self, rev: str) -> str:
        """Return the tip ``rev`` names."""
        if self.fault is not None:
            raise WheresatGraphError(self.fault)
        return self.tips[rev]

    def is_ancestor(self, ancestor: str, descendant: str) -> Ancestry:
        """Answer whether ``ancestor`` is reachable from ``descendant``."""
        if self.ancestry_fault is not None:
            raise WheresatGraphError(self.ancestry_fault)
        pair = (ancestor, descendant)
        if pair in self.unknown:
            return Ancestry.UNKNOWN
        if ancestor == descendant or pair in self.ancestors:
            return Ancestry.ANCESTOR
        return Ancestry.NOT_ANCESTOR


@dataclasses.dataclass(frozen=True, slots=True)
class _Records:
    """A record reader that knows only the tips and tombstones it was given.

    ``StackRecordReader`` is a protocol of nine reads, and the ladder's local
    rungs put three of them: the live branch tip and the tombstone listing.
    The others are reached only through the cast at the call site, which is
    what makes the omissions a deliberate answer rather than a double grown
    until it stopped complaining.

    Parameters
    ----------
    preserved : dict[str, str]
        One primary preserved tip per local branch, keyed by the branch's own
        name.
    local : dict[str, str]
        One live branch tip per local branch, keyed by the branch's own name.
    generations : dict[str, tuple[tuple[str, str], ...]]
        Generation-qualified tombstones per branch, as ``(ref, commit)`` pairs.
    fault : str | None
        The fault the tombstone read raises, or ``None`` to answer.
    local_fault : str | None
        The fault the live branch read raises, or ``None`` to answer.

    """

    preserved: dict[str, str]
    local: dict[str, str] = dataclasses.field(default_factory=dict)
    generations: dict[str, tuple[tuple[str, str], ...]] = dataclasses.field(
        default_factory=dict
    )
    fault: str | None = None
    local_fault: str | None = None

    def branch_tip(self, branch: str) -> str | None:
        """Return the live tip for ``branch``, or report the configured fault."""
        if self.local_fault is not None:
            raise stack_record_ports.StackRecordError(self.local_fault)
        return self.local.get(branch)

    def tombstone(self, branch: str) -> str | None:
        """Return the primary tip preserved for ``branch``, or raise on fault.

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
        return self.preserved.get(branch)

    def tombstones(self, branch: str) -> tuple[tuple[str, str], ...]:
        """Return the primary and generation tombstones for ``branch``."""
        if self.fault is not None:
            raise stack_record_ports.StackRecordError(self.fault)
        entries = []
        primary = self.preserved.get(branch)
        if primary is not None:
            entries.append((stack_record_git.tombstone_ref_path(branch), primary))
        entries.extend(self.generations.get(branch, ()))
        return tuple(entries)


def _record(parent: str, base: str = "0" * 40) -> stack_records.StackRecord:
    """Return a child's record naming ``parent`` as its stack parent."""
    parsed = stack_record_git.parse_parent(f"v1:branch:{parent}")
    if parsed is None:
        msg = f"the test record's parent spelling must parse: {parent!r}"
        raise ValueError(msg)
    return stack_records.StackRecord(
        branch="child",
        parent=parsed,
        base=base,
        recorded_from="0" * 40,
        evidence=stack_records.EVIDENCE_BIRTH,
    )


def _head(
    graph: _Graph,
    records: _Records,
    parent: str,
    base: str = "0" * 40,
) -> tuple[wheresat_heads.ParentHead | None, str | None]:
    """Return what the ladder makes of a child whose record names ``parent``."""
    return wheresat_heads.parent_head(
        # The double answers only the three reads this ladder's local rungs put.
        typ.cast("wheresat_ports.WheresatGraph", graph),
        typ.cast("stack_record_ports.StackRecordReader", records),
        _record(parent, base),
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
        tip, RefName(stack_record_git.tombstone_ref_path("topic"))
    ), "the tip is found under the branch's own name, not the qualified one"


def test_a_plain_parent_ref_searches_by_itself() -> None:
    """A record naming a bare branch is not rewritten before it is searched."""
    tip = "7" * 40

    head, _ = _head(_Graph({}), _Records({"topic": tip}), "topic")

    assert head == wheresat_heads.ParentHead(
        tip, RefName(stack_record_git.tombstone_ref_path("topic"))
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

    assert head == wheresat_heads.ParentHead(tip, RefName(recorded)), (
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

    assert head == wheresat_heads.ParentHead(remote_tip, RefName(recorded)), (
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
        tip, RefName(stack_record_git.tombstone_ref_path("topic"))
    ), "a local parent's head still comes from the tombstone git plonk wrote"
    assert reason is None, "and a tombstone that was read reports no fault"


def test_a_live_local_parent_is_the_head_when_it_descends_from_the_boundary() -> None:
    """The current live branch answers before the remote and old tombstones."""
    live = "1" * 40
    base = "a" * 40
    old = "2" * 40
    records = _Records({"topic": old}, local={"topic": live})

    head, reason = _head(
        _Graph({}, ancestors=frozenset({(base, live)})),
        records,
        "topic",
        base=base,
    )

    assert head == wheresat_heads.ParentHead(live, RefName("refs/heads/topic")), (
        "the live branch is the candidate that descends from the child's boundary"
    )
    assert reason is None, "a selected candidate reports no fault"


def test_an_old_child_selects_the_old_tombstone_over_a_new_live_parent() -> None:
    """A reused parent name serves the old child from the old incarnation.

    The new live ``topic`` branched from the trunk, so the old child's boundary
    is not in its history. Preferring the live ref unconditionally would hand
    the parent-history gate a head the child never had and reject the valid
    boundary.
    """
    live = "1" * 40
    old = "2" * 40
    base = "3" * 40
    records = _Records({"topic": old}, local={"topic": live})

    head, reason = _head(
        _Graph({}, ancestors=frozenset({(base, old)})),
        records,
        "topic",
        base=base,
    )

    assert head == wheresat_heads.ParentHead(
        old, RefName(stack_record_git.tombstone_ref_path("topic"))
    ), "the tombstone from the child's incarnation is selected"
    assert reason is None, "choosing a compatible candidate is not a fault"


def test_a_new_child_selects_the_live_parent_over_an_old_tombstone() -> None:
    """The new child's boundary is on the live incarnation, not the tombstone."""
    live = "4" * 40
    old = "5" * 40
    base = "6" * 40
    records = _Records({"topic": old}, local={"topic": live})

    head, reason = _head(
        _Graph({}, ancestors=frozenset({(base, live)})),
        records,
        "topic",
        base=base,
    )

    assert head == wheresat_heads.ParentHead(live, RefName("refs/heads/topic")), (
        "the live branch descends from the new child's boundary"
    )
    assert reason is None, "the incompatible old tombstone is skipped"


def test_children_of_both_incarnations_recover_their_own_parent_head() -> None:
    """The same repository answers old and new children differently."""
    live = "7" * 40
    old = "8" * 40
    old_base = "9" * 40
    new_base = "b" * 40
    records = _Records({"topic": old}, local={"topic": live})
    graph = _Graph({}, ancestors=frozenset({(old_base, old), (new_base, live)}))

    old_head, old_reason = _head(graph, records, "topic", base=old_base)
    new_head, new_reason = _head(graph, records, "topic", base=new_base)

    assert old_head == wheresat_heads.ParentHead(
        old, RefName(stack_record_git.tombstone_ref_path("topic"))
    ), "the old child recovers the old incarnation's tip"
    assert new_head == wheresat_heads.ParentHead(live, RefName("refs/heads/topic")), (
        "the new child recovers the live incarnation's tip"
    )
    assert old_reason is None, "the old child's recovery reports no fault"
    assert new_reason is None, "the new child's recovery reports no fault"


def test_a_retained_generation_tombstone_is_selected_for_the_old_child() -> None:
    """An archived tombstone still answers after its primary ref was retired."""
    live = "c" * 40
    old = "d" * 40
    base = "e" * 40
    generation_ref = stack_record_git.tombstone_generation_ref_path("topic", old)
    records = _Records(
        {},
        local={"topic": live},
        generations={"topic": ((generation_ref, old),)},
    )

    head, reason = _head(
        _Graph({}, ancestors=frozenset({(base, old)})),
        records,
        "topic",
        base=base,
    )

    assert head == wheresat_heads.ParentHead(old, RefName(generation_ref)), (
        "the generation-qualified tombstone is still evidence for the old child"
    )
    assert reason is None, "reading a retained generation is not a fault"


def test_the_remote_tracking_ref_answers_when_the_live_parent_is_gone() -> None:
    """Without a live branch, the remote tip answers when it continues the tombstone."""
    live = "f" * 40
    old = "1" * 40
    base = "2" * 40
    remote = "refs/remotes/origin/topic"
    records = _Records({"topic": old})

    head, reason = _head(
        _Graph(
            {remote: live},
            ancestors=frozenset({(base, live), (base, old), (old, live)}),
        ),
        records,
        "topic",
        base=base,
    )

    assert head == wheresat_heads.ParentHead(live, RefName(remote)), (
        "the remote-tracking ref is the deepest tip on the one lineage"
    )
    assert reason is None, "the chosen remote head reports no fault"


def test_divergent_incarnations_sharing_a_boundary_are_indeterminate() -> None:
    """Two compatible tips cannot tell which incarnation the child inherited."""
    live = "f" * 40
    old = "1" * 40
    base = "2" * 40
    records = _Records({"topic": old}, local={"topic": live})

    head, reason = _head(
        _Graph({}, ancestors=frozenset({(base, live), (base, old)})),
        records,
        "topic",
        base=base,
    )

    assert head is None, (
        "choosing the first compatible tip could hand the gates the wrong "
        "incarnation for an old child"
    )
    assert reason is not None, "the ambiguity is reported rather than guessed"
    assert "ambiguous" in reason, (
        f"the reason says the incarnation is ambiguous, got: {reason!r}"
    )
    assert "divergent" in reason, (
        f"the reason names the divergent incarnations, got: {reason!r}"
    )


def test_an_unanswered_ancestry_question_is_not_treated_as_compatible() -> None:
    """An unknown compatibility answer is reported instead of skipped."""
    live = "3" * 40
    old = "4" * 40
    base = "5" * 40
    records = _Records({"topic": old}, local={"topic": live})
    graph = _Graph(
        {},
        ancestors=frozenset({(base, old)}),
        unknown=frozenset({(base, live)}),
    )

    head, reason = _head(graph, records, "topic", base=base)

    assert head is None, (
        "an unknown compatibility could hide a divergent incarnation, so no "
        "head is selected"
    )
    assert reason is not None, "the unanswered comparison is reported as a fault"
    assert "ambiguous" in reason, (
        f"the reason says the parent head is ambiguous, got: {reason!r}"
    )
    assert "could not be established" in reason, (
        f"the reason names the unanswered compatibility question, got: {reason!r}"
    )


def test_when_every_compatibility_answer_is_unknown_no_head_is_selected() -> None:
    """Unknown answers cannot silently fall through to the first candidate."""
    live = "3" * 40
    old = "4" * 40
    base = "5" * 40
    records = _Records({"topic": old}, local={"topic": live})
    graph = _Graph(
        {},
        unknown=frozenset({(base, live), (base, old)}),
    )

    head, reason = _head(graph, records, "topic", base=base)

    assert head is None, "no compatible incarnation can be established"
    assert reason is not None, "the ambiguity is reported"
    assert "ambiguous" in reason, (
        f"the reason says the parent head is ambiguous, got: {reason!r}"
    )


def test_a_rewritten_parent_falls_back_to_the_first_candidate() -> None:
    """When no incarnation descends from the boundary the gate still refutes."""
    live = "6" * 40
    old = "7" * 40
    base = "8" * 40
    records = _Records({"topic": old}, local={"topic": live})

    head, reason = _head(_Graph({}), records, "topic", base=base)

    assert head == wheresat_heads.ParentHead(live, RefName("refs/heads/topic")), (
        "the first candidate is returned so parent-history-intact can fail it"
    )
    assert reason is None, "a rewritten parent is not a ladder fault"


def test_an_ancestry_fault_stops_the_ladder() -> None:
    """A comparison Git cannot answer is reported rather than guessed around."""
    live = "9" * 40
    old = "a" * 40
    base = "b" * 40
    records = _Records({"topic": old}, local={"topic": live})

    head, reason = _head(
        _Graph({}, ancestry_fault="the object would not open"),
        records,
        "topic",
        base=base,
    )

    assert head is None, "a fault offers no head"
    assert reason is not None, "the fault is reported"
    assert "the object would not open" in reason, (
        f"the reason carries Git's explanation, got: {reason!r}"
    )


def test_a_live_branch_fault_stops_the_ladder() -> None:
    """A live branch that could not be read is not silently skipped."""
    remote = "refs/remotes/origin/topic"
    old = "c" * 40
    records = _Records(
        {"topic": old},
        local_fault="the branch ref would not open",
    )

    head, reason = _head(_Graph({remote: "d" * 40}), records, "topic")

    assert head is None, "a live-branch fault offers no head"
    assert reason is not None, f"the live-branch fault is reported, got: {reason!r}"
    assert "the branch ref would not open" in reason, (
        f"the reason carries Git's explanation, got: {reason!r}"
    )


def test_a_single_candidate_is_returned_without_an_ancestry_question() -> None:
    """One candidate needs no comparison against the child boundary."""
    live = "e" * 40
    records = _Records({}, local={"topic": live})

    head, reason = _head(
        _Graph({}, ancestry_fault="should not be asked"),
        records,
        "topic",
        base="f" * 40,
    )

    assert head == wheresat_heads.ParentHead(live, RefName("refs/heads/topic")), (
        "the only candidate is returned as it stands"
    )
    assert reason is None, "no ancestry question means no first-candidate fault"
