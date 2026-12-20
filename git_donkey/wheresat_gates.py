"""The eight gates ``git wheresat`` weighs a candidate boundary against.

A gate is one named question with one of three answers: it passed, it went
against the candidate, or the repository could not answer it. Eight of them are
evaluated for every candidate, which is what makes INV-4 a truth table rather
than a set of scenarios: a boundary holds only while every applicable gate
passed, and the assessment reads that conjunction off these results.

INV-5 is decided here, once, by :func:`ancestry_outcome`: an ancestry question
Git could not answer is ``Ancestry.UNKNOWN``, which yields ``INDETERMINATE`` and
never ``FAILED``, so no refusal can rest on a question that was never put.

Every answer a gate needs arrives in the
:class:`~git_donkey.wheresat_records.GraphFacts` it is handed, which is what
makes the table checkable; no gate reaches back into a repository, a filesystem,
or a network.

Applicability is decided from the run's inputs, never from what collection
happened to bring back. A run that named a parent pull request applies the gates
about one even when the parent could not be resolved, so a fault cannot shrink
the conjunction and a run cannot establish a boundary on a question it never
asked. The gates about a parent's history are the one place a recovered answer
widens the conjunction: a parent head is known whenever the parent's tombstone or
remote-tracking ref survives, and a run holding one is judged against it, so a
boundary that no longer lies on the parent's history is refused rather than
established out of the record alone. Gate 7's four clauses live in
:mod:`git_donkey.wheresat_landed` and are evaluated through
:func:`~git_donkey.wheresat_landed.replay_range_excludes_landed`; its prefix
comparison is the one a rewritten parent leaves standing, because an amend moves
a commit and keeps its content.

Nothing here reaches a verdict: :func:`gate_results` returns the gates for one
candidate, and :mod:`git_donkey.wheresat_policy` weighs them into an assessment.
That assessment also reads three helpers — the not-applicable result, the
listed range, and the abbreviated commit — because the demotion rule and the
partition it builds are stated in the same terms the gates use.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import typing as typ

from git_donkey import stack_records
from git_donkey.wheresat_records import (
    GATE_NAMES,
    Ancestry,
    BoundaryRequest,
    Candidate,
    GateName,
    GateOutcome,
    GateResult,
    GraphFacts,
    ParentPullRequest,
    is_record_kind,
    range_key,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

from git_donkey.wheresat_landed import (
    _Clause as _Clause,
)
from git_donkey.wheresat_landed import (
    _deciding as _deciding,
)
from git_donkey.wheresat_landed import (
    _patch_clause as _patch_clause,
)
from git_donkey.wheresat_landed import (
    _prefix_clause as _prefix_clause,
)
from git_donkey.wheresat_landed import (
    _suffix_clause as _suffix_clause,
)
from git_donkey.wheresat_landed import (
    _tree_clause as _tree_clause,
)
from git_donkey.wheresat_landed import (
    listed_range as listed_range,
)
from git_donkey.wheresat_landed import (
    replay_range_excludes_landed as replay_range_excludes_landed,
)
from git_donkey.wheresat_landed import (
    short_commit as short_commit,
)

_NO_PARENT: typ.Final = "the run did not set out to consult a parent pull request"
"""Why the gates about a parent pull request do not apply to a run."""

_NO_PARENT_HEAD: typ.Final = "no parent head was recovered or sought"
"""Why the parent-history gate does not apply when nothing named a head."""

_UNRESOLVED_PARENT: typ.Final = "the parent pull request could not be resolved"
"""What a gate about the parent reports when there is no parent to report on."""

_NO_HEAD_ORIGIN: typ.Final = "no parent head ref was fetched, so its origin is unknown"
"""What gate 1 reports when the run never fetched the head it read."""

_POLARITY_WORDS: typ.Final[cabc.Mapping[Ancestry, str]] = {
    Ancestry.ANCESTOR: "is",
    Ancestry.NOT_ANCESTOR: "is not",
}
"""How the two decidable ancestry answers read in a gate's detail."""

type _Evaluator = cabc.Callable[[_GateInputs], GateResult]


def ancestry_outcome(observed: Ancestry, *, expect: Ancestry) -> GateOutcome:
    """Map an ancestry answer to a gate outcome for the expected polarity.

    This is the one place where "an error is not a negative answer" is decided:
    an ancestry question Git could not answer yields ``INDETERMINATE``, never
    ``FAILED``, so no refutation can rest on a question that was never put.

    Parameters
    ----------
    observed : Ancestry
        Answer the run recorded for one ordered ancestry question.
    expect : Ancestry
        Answer that satisfies the gate.

    Returns
    -------
    GateOutcome
        ``PASSED`` when the answer is the expected one, ``FAILED`` when it is
        the opposite one, and ``INDETERMINATE`` when there is no answer.

    Examples
    --------
    >>> ancestry_outcome(Ancestry.UNKNOWN, expect=Ancestry.ANCESTOR).value
    'indeterminate'

    """
    if observed is Ancestry.UNKNOWN:
        return GateOutcome.INDETERMINATE
    return GateOutcome.PASSED if observed is expect else GateOutcome.FAILED


@dataclasses.dataclass(frozen=True, slots=True)
class _GateInputs:
    """One candidate, with every answer the gates read and their scope.

    ``parent_gates`` says whether the gates about a parent pull request apply.
    It is resolved once per candidate from the run's inputs, so no gate decides
    applicability for itself and quietly narrows the set of questions asked.
    """

    request: BoundaryRequest
    candidate: Candidate
    facts: GraphFacts
    parent: ParentPullRequest | None
    parent_gates: bool


def _ancestry(facts: GraphFacts, left: str, right: str) -> Ancestry:
    """Return the recorded answer to one ordered ancestry question."""
    return facts.ancestry.get((left, right), Ancestry.UNKNOWN)


def _ancestry_detail(observed: Ancestry, *, left: str, right: str) -> str:
    """Return how one ancestry answer reads in a gate's detail line."""
    near, far = short_commit(left), short_commit(right)
    if observed is Ancestry.UNKNOWN:
        return f"Git could not answer whether {near} is an ancestor of {far}"
    return f"{near} {_POLARITY_WORDS[observed]} an ancestor of {far}"


def _ancestor_gate(
    name: GateName, facts: GraphFacts, *, left: str, right: str
) -> GateResult:
    """Return the gate result for "``left`` is an ancestor of ``right``"."""
    observed = _ancestry(facts, left, right)
    return GateResult(
        name,
        ancestry_outcome(observed, expect=Ancestry.ANCESTOR),
        _ancestry_detail(observed, left=left, right=right),
    )


def not_applicable(name: GateName, why: str) -> GateResult:
    """Return the result for a gate whose subject the run never set out to use.

    The outcome is ``INDETERMINATE`` because such a gate did not pass, and
    ``applicable`` is what tells a reader it was never put rather than left
    unanswered.

    Parameters
    ----------
    name : GateName
        Gate this result belongs to.
    why : str
        Why the gate's subject does not apply to this candidate.

    Returns
    -------
    GateResult
        The gate's result, marked inapplicable and carrying ``why`` as its
        detail.

    """
    return GateResult(name, GateOutcome.INDETERMINATE, why, applicable=False)


def _parent_identity_gate(inputs: _GateInputs) -> GateResult:
    """Gate 1: the parent consulted is the one requested, from its own repo."""
    name = GateName.PARENT_IDENTITY_MATCHES
    parent = inputs.parent
    if not inputs.parent_gates:
        return not_applicable(name, _NO_PARENT)
    if parent is None:
        return GateResult(name, GateOutcome.INDETERMINATE, _UNRESOLVED_PARENT)
    requested = inputs.request.parent
    if requested is not None and requested != parent.identity:
        found = stack_records.identity_text(parent.identity)
        return GateResult(
            name,
            GateOutcome.FAILED,
            f"the parent resolved to {found}, not the requested "
            f"{stack_records.identity_text(requested)}",
        )
    if parent.head_fetched_from is None:
        return GateResult(name, GateOutcome.INDETERMINATE, _NO_HEAD_ORIGIN)
    if parent.head_fetched_from != parent.head_repository:
        return GateResult(
            name,
            GateOutcome.FAILED,
            f"the parent head was fetched from {parent.head_fetched_from} rather "
            f"than from its own {parent.head_repository}",
        )
    return GateResult(
        name,
        GateOutcome.PASSED,
        f"the parent head came from its own {parent.head_repository}",
    )


def _parent_merged_gate(inputs: _GateInputs) -> GateResult:
    """Gate 2: the parent pull request reports itself merged."""
    name = GateName.PARENT_MERGED
    if not inputs.parent_gates:
        return not_applicable(name, _NO_PARENT)
    parent = inputs.parent
    if parent is None:
        return GateResult(name, GateOutcome.INDETERMINATE, _UNRESOLVED_PARENT)
    if not parent.merged:
        return GateResult(
            name,
            GateOutcome.FAILED,
            "the parent pull request is not merged, so its work has not landed",
        )
    if parent.merged_at is None:
        return GateResult(
            name,
            GateOutcome.INDETERMINATE,
            "the parent pull request reports itself merged and names no instant",
        )
    return GateResult(
        name, GateOutcome.PASSED, f"the parent merged at {parent.merged_at}"
    )


def _landed_reachable_gate(inputs: _GateInputs) -> GateResult:
    """Gate 3: the parent's integration commit is on the replay target."""
    name = GateName.LANDED_REACHABLE_FROM_TARGET
    landed = inputs.facts.landed
    if not inputs.parent_gates:
        return not_applicable(name, _NO_PARENT)
    if landed is None:
        return GateResult(
            name,
            GateOutcome.INDETERMINATE,
            "no integration commit was resolved for the parent pull request",
        )
    return _ancestor_gate(
        name,
        inputs.facts,
        left=landed,
        right=inputs.request.target,
    )


def _boundary_is_ancestor_gate(inputs: _GateInputs) -> GateResult:
    """Gate 4: the candidate boundary lies on the child's own history."""
    return _ancestor_gate(
        GateName.BOUNDARY_IS_ANCESTOR_OF_CHILD,
        inputs.facts,
        left=inputs.candidate.commit,
        right=inputs.request.child_tip,
    )


def _replay_range_gate(inputs: _GateInputs) -> GateResult:
    """Gate 5: the child has work to replay from the candidate boundary."""
    name = GateName.REPLAY_RANGE_NON_EMPTY
    commit = inputs.candidate.commit
    child_tip = inputs.request.child_tip
    contents = listed_range(inputs.facts, commit, child_tip)
    if contents is None:
        return GateResult(
            name,
            GateOutcome.INDETERMINATE,
            f"the replay range {range_key(commit, child_tip)} was not listed",
        )
    if not contents.commits:
        return GateResult(
            name,
            GateOutcome.FAILED,
            f"the replay range {range_key(commit, child_tip)} is empty, so the "
            "child has no work to replay",
        )
    return GateResult(
        name,
        GateOutcome.PASSED,
        f"the replay range {range_key(commit, child_tip)} holds "
        f"{len(contents.commits)} commit(s)",
    )


def _parent_history_gate(inputs: _GateInputs) -> GateResult:
    """Gate 6: the candidate lies on the parent's own history."""
    name = GateName.PARENT_HISTORY_INTACT
    parent_head = inputs.facts.parent_head
    if not (inputs.parent_gates or parent_head is not None):
        return not_applicable(name, _NO_PARENT_HEAD)
    if parent_head is None:
        return GateResult(
            name,
            GateOutcome.INDETERMINATE,
            "the parent head could not be recovered",
        )
    return _ancestor_gate(
        name,
        inputs.facts,
        left=inputs.candidate.commit,
        right=parent_head,
    )


def _replay_range_excludes_landed_gate(inputs: _GateInputs) -> GateResult:
    """Gate 7: the replay range holds no work the parent already landed.

    The clauses are in :mod:`git_donkey.wheresat_landed`; the inputs this
    module owns are unpacked here so the evaluator map keeps one signature.

    Returns
    -------
    GateResult
        The gate's result, without re-deciding any of its clauses.

    """
    return replay_range_excludes_landed(
        inputs.facts,
        parent_gates=inputs.parent_gates,
        commit=inputs.candidate.commit,
        child_tip=inputs.request.child_tip,
    )


def _record_superseded_gate(inputs: _GateInputs) -> GateResult:
    """Gate 8: no parent integration is inferred to supersede the stack record.

    A discarded child tip or a proven later integration demotes the record.
    An unknown ordering leaves the attested claim unanswered.

    Returns
    -------
    GateResult
        The gate's result for the record, or a not-applicable one when the
        candidate is not a stack record.

    """
    name = GateName.RECORD_NOT_SUPERSEDED
    if not is_record_kind(inputs.candidate.kind):
        return not_applicable(name, "the candidate is not a stack record")
    recorded_from = inputs.facts.record_recorded_from
    if recorded_from is None:
        return GateResult(
            name,
            GateOutcome.INDETERMINATE,
            "the record does not name the child tip it was written from",
        )
    commit = inputs.candidate.commit
    child_tip = inputs.request.child_tip
    clause = _deciding(
        _recorded_from_clause(inputs.facts, child_tip, recorded_from),
        _landed_since_record_clause(
            inputs.facts, commit, inputs.parent.merged_at if inputs.parent else None
        ),
    )
    return GateResult(name, clause.outcome, clause.detail)


def _recorded_from_clause(
    facts: GraphFacts,
    child_tip: str,
    recorded_from: str,
) -> _Clause:
    """Whether the tip the record was written from is still on the child's history."""
    if recorded_from == child_tip:
        return _Clause(
            GateOutcome.PASSED,
            "the record was written from the child's current tip",
        )
    observed = _ancestry(facts, recorded_from, child_tip)
    if observed is Ancestry.ANCESTOR:
        return _Clause(
            GateOutcome.PASSED,
            f"the record was written from {short_commit(recorded_from)}, which the "
            "child has since built on",
        )
    return _Clause(
        ancestry_outcome(observed, expect=Ancestry.ANCESTOR),
        _ancestry_detail(observed, left=recorded_from, right=child_tip),
    )


def _landed_since_record_clause(
    facts: GraphFacts,
    commit: str,
    merged_at: str | None,
) -> _Clause:
    """Check integration ordering only if the landing excludes the boundary."""
    landed = facts.landed
    if landed is None:
        return _Clause(
            GateOutcome.PASSED,
            "no parent integration is visible to supersede the record",
        )
    observed = _ancestry(facts, commit, landed)
    if observed is Ancestry.ANCESTOR:
        return _Clause(
            GateOutcome.PASSED,
            f"the parent's integration {short_commit(landed)} still holds the recorded "
            "boundary",
        )
    if observed is Ancestry.UNKNOWN:
        return _Clause(
            ancestry_outcome(observed, expect=Ancestry.ANCESTOR),
            _ancestry_detail(observed, left=commit, right=landed),
        )
    return _integration_order(facts, landed, merged_at)


def _integration_order(
    facts: GraphFacts, landed: str, merged_at: str | None
) -> _Clause:
    """Compare graph positions without assuming that commit dates order writes."""
    if _target_includes_integration(facts, landed):
        return _Clause(
            GateOutcome.PASSED,
            "the refresh target already included the parent's integration",
        )
    observed = _utc_second(facts.recorded_at)
    merged = _utc_second(merged_at)
    if observed is not None and merged is not None:
        if observed == merged:
            return _Clause(
                GateOutcome.INDETERMINATE,
                "the refresh and integration observations share one second",
            )
        return _Clause(
            GateOutcome.FAILED if merged > observed else GateOutcome.PASSED,
            "the forge integration followed the refresh observation"
            if merged > observed
            else "the refresh observation followed the forge integration",
        )
    return _Clause(
        GateOutcome.INDETERMINATE,
        "the integration order relative to the refresh target is unknown",
    )


_GATE_EVALUATORS: typ.Final[cabc.Mapping[GateName, _Evaluator]] = {
    GateName.PARENT_IDENTITY_MATCHES: _parent_identity_gate,
    GateName.PARENT_MERGED: _parent_merged_gate,
    GateName.LANDED_REACHABLE_FROM_TARGET: _landed_reachable_gate,
    GateName.BOUNDARY_IS_ANCESTOR_OF_CHILD: _boundary_is_ancestor_gate,
    GateName.REPLAY_RANGE_NON_EMPTY: _replay_range_gate,
    GateName.PARENT_HISTORY_INTACT: _parent_history_gate,
    GateName.REPLAY_RANGE_EXCLUDES_LANDED_WORK: _replay_range_excludes_landed_gate,
    GateName.RECORD_NOT_SUPERSEDED: _record_superseded_gate,
}
"""The evaluator of each gate, so the order and the coverage come from one list."""


def gate_results(
    request: BoundaryRequest,
    candidate: Candidate,
    facts: GraphFacts,
    parent: ParentPullRequest | None,
) -> tuple[GateResult, ...]:
    """Evaluate every gate against one candidate boundary.

    Every gate is evaluated and returned, whether or not it applies, in
    ``GATE_NAMES`` order: the report's table, the count of gates that applied,
    and the conjunction the assessment reads are then three readings of one
    sequence. A gate that does not apply is returned with ``applicable=False``
    and no claim either way.

    Parameters
    ----------
    request : BoundaryRequest
        What the run set out to answer.
    candidate : Candidate
        Boundary the gates are asked about.
    facts : GraphFacts
        The graph answers the gates read.
    parent : ParentPullRequest | None
        The parent pull request, when one was resolved.

    Returns
    -------
    tuple[GateResult, ...]
        One result per gate, in ``GATE_NAMES`` order.

    """
    inputs = _GateInputs(
        request=request,
        candidate=candidate,
        facts=facts,
        parent=parent,
        parent_gates=_parent_required(request, parent),
    )
    return tuple(_GATE_EVALUATORS[name](inputs) for name in GATE_NAMES)


def _parent_required(
    request: BoundaryRequest,
    parent: ParentPullRequest | None,
) -> bool:
    """Return whether the run set out to consult a parent pull request.

    This is the run's plan, not what collection produced: a run that was asked
    for a parent pull request set out to consult one even when the request
    failed, and a run that was not has no parent in play to be judged against.
    A run that went looking and came back empty therefore refuses instead of
    establishing a boundary no gate about the parent examined.

    Returns
    -------
    bool
        Whether the gates about a parent pull request apply to this run.

    """
    return request.parent is not None or parent is not None


def _utc_second(value: str | None) -> dt.datetime | None:
    """Read an aware UTC observation conservatively at whole-second precision."""
    if value is None:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.utcoffset() != dt.timedelta(0):
        return None
    return parsed.replace(microsecond=0)


def _target_includes_integration(facts: GraphFacts, landed: str) -> bool:
    """Read target inclusion without guessing chronology from older targets."""
    target = facts.recorded_target
    if target is None:
        return False
    return target == landed or _ancestry(facts, landed, target) is Ancestry.ANCESTOR
