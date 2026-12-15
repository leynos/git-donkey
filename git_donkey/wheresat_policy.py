"""What the ``git wheresat`` gates' results mean for a boundary.

The gates are asked in :mod:`git_donkey.wheresat_gates`, which answers each named
question with one of three results. This module is what reads them into a
verdict, and it is pure: no Git, no filesystem, no network, and no process, so
an assessment is a function of values and a property test can hand it any
corpus of answers it likes.

Reading the results is where INV-2, INV-2b, and INV-4 are decided. A candidate
serves as the boundary when every applicable gate passed *and*
:func:`may_establish` permits its support — one deliberate statement, or two
independent derived sources, where a source is the kind of evidence and not the
question a rung happened to ask. Of the commits that could serve, the ones at the
strongest rank present are the only candidates left: a commit a deliberate
statement names outranks one computed from surviving history, which is the
precedence ADR-006 ranks the evidence sources by and not a preference for the
first candidate read. One commit left is the answer; two at the same rank are an
ambiguity, which is a refusal rather than a coin toss; and none is a refusal
when every candidate was answered and a "could not tell" when one that could
have established was not, which is INV-5 read from the other end.

A record whose attested claim a later integration superseded is not thrown away.
Gate 8 refuses the claim, and the record is read as derived evidence: it may
still support the commit it names once another source agrees with it. That
demotion, and the reading of the gates an established boundary reports as the
conjunction that carried it, is the one place the assessment restates what the
gates said — the gates themselves stay a truth table over questions asked.
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git_donkey.wheresat_gates import (
    gate_results,
    listed_range,
    not_applicable,
    short_commit,
)
from git_donkey.wheresat_records import (
    Assessment,
    AttestedCandidate,
    BoundaryRequest,
    Candidate,
    CommitRange,
    Established,
    Establishing,
    GateName,
    GateOutcome,
    GateResult,
    GraphFacts,
    Indeterminate,
    InferredCandidate,
    ParentPullRequest,
    Unresolved,
    demoted,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_DEMOTED: typ.Final = (
    "the record's attested claim was superseded, so its evidence is read as derived"
)
"""Why gate 8 no longer applies to a record a later integration demoted."""

_REQUIRED_SOURCES: typ.Final = 2
"""How many independent kinds of derived evidence corroborate a boundary.

A kind is one method of observation, so the merge base of the child and the
target and the merge base of the child and the parent's head are one source
between them however the two questions are worded, and a rewritten child that
collapses both onto the same commit corroborates nothing.
"""

_ATTESTED_RANK: typ.Final = 0
"""Rank of a commit carried by a deliberate statement naming it."""

_DERIVED_RANK: typ.Final = 1
"""Rank of a commit carried by evidence computed from surviving history."""


def may_establish(support: cabc.Sequence[Candidate]) -> bool:
    """Return whether this support may establish a boundary.

    One attested candidate is enough: a stack record or a pull request head
    names the boundary by a deliberate act. Derived evidence is not, so two
    candidates naming one commit establish it only when they come from
    independent sources — recorded reflogs expire, and a fork point and a merge
    base over the same history can share one mistake.

    A source is the method that produced the evidence, which its kind names,
    and never the question that method was asked. The merge base of the child
    and the target and the merge base of the child and the parent's head are
    one computation put twice, and a rewritten child collapses both of them
    onto the same trunk commit — so counting them as two sources is counting
    one answer twice, in exactly the shape the rule exists to catch. Two
    candidates of one kind are therefore one source, however their questions
    are worded.

    Inferred evidence never establishes, whatever corroborates it, and a
    boundary's support never holds it.

    Parameters
    ----------
    support : collections.abc.Sequence[Candidate]
        Candidates that passed every applicable gate and name one commit.

    Returns
    -------
    bool
        Whether the set may serve as the boundary's support.

    """
    establishing = [
        candidate
        for candidate in support
        if not isinstance(candidate, InferredCandidate)
    ]
    if not establishing:
        return False
    if any(isinstance(candidate, AttestedCandidate) for candidate in establishing):
        return True
    # Counted by kind, which names the method, and not by the descriptive
    # source string: two rungs of one kind are one observation of the history
    # however differently they word the question that produced it.
    sources = {candidate.kind for candidate in establishing}
    return len(sources) >= _REQUIRED_SOURCES


@dataclasses.dataclass(frozen=True, slots=True)
class _Checked:
    """One candidate with its gate results and what those results allow.

    ``support`` is the candidate as it may establish a boundary: ``None`` for
    inferred evidence, and the candidate demoted to derived evidence when gate 8
    refused a record's attested claim. It is therefore not ``original``, which
    is kept so a report can name the evidence the assessment was handed.
    """

    original: Candidate
    support: Establishing | None
    gates: tuple[GateResult, ...]
    refused: bool
    pending: bool


def _check(
    request: BoundaryRequest,
    candidate: Candidate,
    facts: GraphFacts,
    parent: ParentPullRequest | None,
) -> _Checked:
    """Evaluate one candidate and classify what its gates allow."""
    gates = gate_results(request, candidate, facts, parent)
    deciding = [
        gate
        for gate in gates
        if gate.applicable and gate.outcome is not GateOutcome.PASSED
    ]
    return _Checked(
        original=candidate,
        support=_establishing_from(candidate, superseded=_superseded(gates)),
        gates=gates,
        refused=_refused(deciding),
        pending=any(gate.outcome is GateOutcome.INDETERMINATE for gate in deciding),
    )


def _refused(deciding: cabc.Sequence[GateResult]) -> bool:
    """Return whether a gate refused the candidate's claim altogether.

    Gate 8 is the one exception: a superseded record's claim is demoted rather
    than refused, so gate 8 answering against it is classified by
    :func:`_establishing_from` instead.

    Returns
    -------
    bool
        Whether an applicable gate other than gate 8 answered against the
        candidate.

    """
    return any(
        gate.outcome is GateOutcome.FAILED
        and gate.name is not GateName.RECORD_NOT_SUPERSEDED
        for gate in deciding
    )


def _superseded(gates: tuple[GateResult, ...]) -> bool:
    """Return whether gate 8 answered against the record's attested claim."""
    return any(
        gate.name is GateName.RECORD_NOT_SUPERSEDED
        and gate.outcome is GateOutcome.FAILED
        for gate in gates
    )


def _establishing_from(
    candidate: Candidate,
    *,
    superseded: bool,
) -> Establishing | None:
    """Return the candidate as it may establish a boundary, if it may at all."""
    match candidate:
        case InferredCandidate():
            return None
        case AttestedCandidate():
            return demoted(candidate) if superseded else candidate
        case _:
            return candidate


def _ordered(checked: _Checked) -> tuple[str, str, str, tuple[str, ...]]:
    """Return the sort key that makes every report independent of input order."""
    candidate = checked.original
    return (
        candidate.commit,
        candidate.kind.value,
        candidate.source,
        candidate.supporting,
    )


def _judged(
    request: BoundaryRequest,
    candidates: tuple[Candidate, ...],
    facts: GraphFacts,
    parent: ParentPullRequest | None,
) -> tuple[_Checked, ...]:
    """Return every candidate with its gates, in canonical order."""
    return tuple(
        sorted(
            (_check(request, one, facts, parent) for one in candidates),
            key=_ordered,
        )
    )


def _cleared(checked: _Checked) -> bool:
    """Return whether the candidate's gates allow it to serve as the boundary."""
    return checked.support is not None and not checked.refused and not checked.pending


def _supports(supporters: cabc.Sequence[_Checked]) -> tuple[Establishing, ...]:
    """Return the support each cleared candidate of a commit carries."""
    return tuple(one.support for one in supporters if one.support is not None)


def _grouped(
    checked: cabc.Sequence[_Checked],
) -> cabc.Mapping[str, tuple[_Checked, ...]]:
    """Return every candidate, grouped by the commit it names, in canonical order."""
    return {
        commit: tuple(one for one in checked if one.original.commit == commit)
        for commit in sorted({one.original.commit for one in checked})
    }


def _serving(
    checked: cabc.Sequence[_Checked],
) -> cabc.Mapping[str, tuple[_Checked, ...]]:
    """Return the commits that could serve, by the support each of them has."""
    cleared = [one for one in checked if _cleared(one)]
    return {
        commit: supporters
        for commit, supporters in _grouped(cleared).items()
        if may_establish(_supports(supporters))
    }


def _rank(supporters: cabc.Sequence[_Checked]) -> int:
    """Return how strongly the evidence names the commit its supporters cover.

    A commit one deliberate statement names outranks a commit computed from
    surviving history, which is the precedence ADR-006 orders the evidence
    sources by: the record was written at branch birth, while a merge base is
    computed from history that may since have been rewritten. A record whose
    attested claim gate 8 demoted carries its commit as derived evidence, and so
    is ranked with the computations rather than above them.

    The rank is read from what the gates left, never from where the candidate
    appeared among the others, so no verdict can depend on the order the
    evidence arrived in (INV-3).

    Returns
    -------
    int
        ``_ATTESTED_RANK`` when a declaration carries the commit, and
        ``_DERIVED_RANK`` when only computations do.

    """
    if any(isinstance(one.support, AttestedCandidate) for one in supporters):
        return _ATTESTED_RANK
    return _DERIVED_RANK


def _preferred(serving: cabc.Mapping[str, tuple[_Checked, ...]]) -> tuple[str, ...]:
    """Return the commits that could serve at the strongest rank present.

    A lower-ranked commit is not a rival to be chosen between: the evidence that
    carries it is exactly the kind the higher-ranked candidate is preferred to,
    so it stops being an answer as soon as one at a stronger rank exists. Two
    commits at the same rank remain rivals, which is what the ambiguity refusal
    is for.

    Returns
    -------
    tuple[str, ...]
        The commits still in the running, in canonical commit order.

    """
    if not serving:
        return ()
    ranks = {commit: _rank(supporters) for commit, supporters in serving.items()}
    strongest = min(ranks.values())
    return tuple(commit for commit, rank in ranks.items() if rank == strongest)


def _carrier(supporters: cabc.Sequence[_Checked]) -> tuple[GateResult, ...]:
    """Return the gates an established boundary reports as its acceptance.

    A record whose claim gate 8 demoted still supports its commit once another
    source corroborates it, but gate 8 answered against that claim. The gates an
    established result reports must be the ones that carried it, so they are
    read from the first supporter whose every applicable gate passed: the
    demoted supporter's refusal remains visible in the refusals a run reports
    when nothing establishes, and cannot turn the established result into a
    false account of the conjunction that produced it.

    When every supporter of the commit was demoted, the corroboration is between
    the demoted evidence itself — INV-2b's rule for derived evidence, which is
    what the demotion leaves — and the first in canonical order carries the
    report. There is no supporter whose every applicable gate passed to read
    from, and :func:`_demoted_gates` says what the demotion reads as instead.

    Returns
    -------
    tuple[GateResult, ...]
        The gates an established boundary reports as the conjunction that
        carried it.

    """
    carrier = next(
        (one for one in supporters if not _has_refusal(one)),
        supporters[0],
    )
    return _demoted_gates(carrier.gates)


def _demoted_gates(gates: tuple[GateResult, ...]) -> tuple[GateResult, ...]:
    """Return gates in which a refusal by demotion reads as not applying.

    Gate 8 is the gate of an *attested* claim, and a record it refused is read
    as derived evidence: the gate did not vanish, it stopped being about the
    evidence that stands. Reporting it as failed would print a refusal beside a
    boundary that holds, and reporting it as passed would say the record's claim
    was accepted; so it is reported as not applying to the evidence the demotion
    left. Nothing is hidden by that: the boundary's ``support`` names the
    demoted candidate, whose class is what says its evidence was read as
    derived, and a run that establishes nothing reads these same gates before
    they are read this way.

    Returns
    -------
    tuple[GateResult, ...]
        The gates, with gate 8's refusal read as not applying to the evidence
        the demotion left.

    """
    return tuple(
        not_applicable(gate.name, _DEMOTED)
        if gate.name is GateName.RECORD_NOT_SUPERSEDED
        and gate.outcome is GateOutcome.FAILED
        else gate
        for gate in gates
    )


def _has_refusal(checked: _Checked) -> bool:
    """Return whether any applicable gate answered against the candidate."""
    return any(
        gate.applicable and gate.outcome is GateOutcome.FAILED for gate in checked.gates
    )


def _standing(checked: _Checked) -> bool:
    """Return whether every applicable gate passed and nothing is still awaited."""
    return not _has_refusal(checked) and not checked.pending


def _included(facts: GraphFacts, commit: str, child_tip: str) -> CommitRange:
    """Return the child's own commits above the boundary, as the run listed them.

    Gate 5 passed for the boundary being reported, so the run did list this
    range and listed it as non-empty; a range that was never listed is reported
    as covering nothing rather than as a partition of the child's history.

    Returns
    -------
    CommitRange
        The listed range, or an empty range when the run never listed it.

    """
    listed = listed_range(facts, commit, child_tip)
    return listed if listed is not None else CommitRange(())


def _established(
    request: BoundaryRequest,
    facts: GraphFacts,
    supporters: cabc.Sequence[_Checked],
    commit: str,
) -> Established:
    """Return the result for a boundary its supporters carry."""
    included = _included(facts, commit, request.child_tip)
    replayed = set(included.commits)
    return Established(
        old_base=commit,
        support=_supports(supporters),
        included=included.commits,
        excluded=tuple(
            one for one in facts.child_history.commits if one not in replayed
        ),
        included_truncated=included.truncated,
        excluded_truncated=facts.child_history.truncated,
        gates=_carrier(supporters),
        durable_ref=None,
    )


def _gate_summary(gates: cabc.Iterable[GateResult]) -> str:
    """Return the gates that did not pass, with what each of them saw."""
    deciding = [
        gate
        for gate in gates
        if gate.applicable and gate.outcome is not GateOutcome.PASSED
    ]
    return "; ".join(
        f"{gate.name.value} {gate.outcome.value}: {gate.detail}" for gate in deciding
    )


def _candidate_reason(checked: _Checked) -> str:
    """Return why one candidate could not serve as the boundary."""
    candidate = checked.original
    commit = short_commit(candidate.commit)
    support = checked.support
    if support is None:
        return (
            f"{commit} is {candidate.kind.value} evidence from {candidate.source}, "
            "which cannot establish a boundary"
        )
    if checked.refused:
        return f"{commit} is refused by {_gate_summary(checked.gates)}"
    if checked.pending:
        return f"{commit} awaits an answer: {_gate_summary(checked.gates)}"
    if support is not candidate:
        return (
            f"{commit} was demoted by {_gate_summary(checked.gates)}, leaving "
            "derived evidence that needs a source of another kind"
        )
    return (
        f"{commit} rests on one source of derived evidence, {support.kind.value}, "
        "which needs a source of another kind"
    )


def _originals(checked: cabc.Sequence[_Checked]) -> tuple[Candidate, ...]:
    """Return the candidates as the sources handed them to the assessment."""
    return tuple(one.original for one in checked)


def _gates(checked: cabc.Sequence[_Checked]) -> tuple[GateResult, ...]:
    """Return every candidate's gates, in the canonical candidate order."""
    return tuple(gate for one in checked for gate in one.gates)


def _pending(checked: cabc.Sequence[_Checked]) -> bool:
    """Return whether evidence that could establish a boundary went unanswered.

    Two candidates are left out. An inferred one can never establish the
    boundary, so the question it could not answer is not one the verdict
    rested on. A refused one has already been ruled out by a gate that answered
    against it, so no answer to its remaining questions could serve it either:
    counting its silence would report "could not tell" and exit ``3`` where the
    evidence supports a refusal, which exits ``1``.

    Returns
    -------
    bool
        Whether a candidate that could have served is waiting for an answer.

    """
    return any(
        one.pending and not one.refused for one in checked if one.support is not None
    )


def _awaiting(checked: cabc.Sequence[_Checked]) -> tuple[str, ...]:
    """Return what each candidate that could establish is still waiting for."""
    return tuple(
        _candidate_reason(one)
        for one in checked
        if one.pending and not one.refused and one.support is not None
    )


def _ambiguous(
    reported: tuple[Candidate, ...],
    gates: tuple[GateResult, ...],
    checked: cabc.Sequence[_Checked],
    commits: tuple[str, ...],
) -> Unresolved | Indeterminate:
    """Return the refusal for a corpus that leaves more than one boundary.

    The commits are the ones still in the running after precedence was applied,
    so the refusal names rivals the evidence really does not choose between
    rather than every commit that cleared its gates.

    A tie is only reported as a refusal while every candidate that could have
    served has been answered. When one of them is still waiting, the run cannot
    claim the evidence is complete: an answer could have cleared that candidate,
    and a clearance at a stronger rank answers over the rivals or joins them, so
    what it could not tell is reported with the rivals it would have displaced.

    Returns
    -------
    Unresolved | Indeterminate
        The refusal naming the rivals the evidence leaves in the running, or
        "could not tell" when a question about one of them went unanswered.

    """
    names = ", ".join(short_commit(one) for one in commits)
    rivals = (
        f"{len(commits)} commits could serve as the boundary ({names}); the "
        "evidence does not choose between them"
    )
    if not _pending(checked):
        return Unresolved(candidates=reported, gates=gates, reasons=(rivals,))
    return Indeterminate(
        candidates=reported,
        gates=gates,
        reasons=(*_awaiting(checked), rivals),
    )


def _twinned_commits(checked: cabc.Sequence[_Checked]) -> tuple[str, ...]:
    """Return the commits only content comparison names, when it names more than one.

    Each of these commits cleared every applicable gate, and every candidate
    naming one is inferred: a ``--deep`` run matched the commit's content
    against the target's, which is evidence a report has to state and cannot
    decide on. A commit whose evidence is derived is left out even when the same
    gate set leaves it unable to serve, because one corroborating kind would be
    enough for it — a shortfall its own reason states and this one would blur.

    Returns
    -------
    tuple[str, ...]
        The commits, in canonical order, when the comparison named more than
        one of them; nothing otherwise, because one commit is not a distinction
        between candidates and its own reason already names it.

    """
    commits = tuple(
        commit
        for commit, named in _grouped(checked).items()
        if all(one.support is None and _standing(one) for one in named)
    )
    return commits if len(commits) > 1 else ()


def _indistinguishable(commits: tuple[str, ...]) -> str:
    """Return what a refusal makes of the commits content comparison matched."""
    names = ", ".join(short_commit(commit) for commit in commits)
    return (
        f"{len(commits)} commits cleared every applicable gate ({names}) and are "
        "named by content comparison alone, which cannot establish a boundary or "
        "choose between them"
    )


def _refusal(
    reported: tuple[Candidate, ...],
    gates: tuple[GateResult, ...],
    checked: cabc.Sequence[_Checked],
) -> Unresolved | Indeterminate:
    """Return why no boundary was established, and how sure the run can be.

    An inferred candidate that went unanswered does not make the run
    indeterminate: its support could never have established the boundary, so the
    question it could not answer is one the verdict never rested on.

    The reasons state each candidate's own shortfall, and then — when content
    comparison matched more than one commit — the distinction between those
    commits, which no single candidate's reason can state: a reader told only
    that each is inferred cannot tell a repository that holds no boundary from
    one that holds several candidates for it.

    Returns
    -------
    Unresolved | Indeterminate
        Why no boundary was established, as a refusal, or as an indeterminate
        result when a candidate that could have established went unanswered.

    """
    reasons = tuple(_candidate_reason(one) for one in checked)
    twinned = _twinned_commits(checked)
    if twinned:
        reasons += (_indistinguishable(twinned),)
    stated = reasons or ("no boundary candidate was found",)
    if _pending(checked):
        return Indeterminate(candidates=reported, gates=gates, reasons=stated)
    return Unresolved(candidates=reported, gates=gates, reasons=stated)


def assess(
    request: BoundaryRequest,
    candidates: tuple[Candidate, ...],
    facts: GraphFacts,
    parent: ParentPullRequest | None,
) -> Assessment:
    """Return the boundary the evidence establishes, or why none was.

    The verdict is read from the candidates that may serve, grouped by the
    commit each names: a candidate serves when every applicable gate passed and
    :func:`may_establish` permits its support. Of the commits that serve, only
    those at the strongest rank present are left in the running, so a commit a
    deliberate statement names answers over one that history was computed for.
    One commit left is the answer; two at the same rank are an ambiguity, which
    is a refusal rather than a coin toss; none is a refusal when every candidate
    was answered, and an indeterminate result when one of them was not.

    An empty ``candidates`` is the answer "nothing here names a boundary". It is
    not how a fault is reported: a source that could not answer reaches the
    caller as a fault, which the caller applies through
    :func:`apply_collection_faults`, because a refusal for a question the
    repository never answered is a wrong answer while "could not tell" is not.

    Parameters
    ----------
    request : BoundaryRequest
        What the run set out to answer.
    candidates : tuple[Candidate, ...]
        Every candidate the evidence sources produced, in any order.
    facts : GraphFacts
        The graph answers the gates read.
    parent : ParentPullRequest | None
        The parent pull request, when one was resolved.

    Returns
    -------
    Assessment
        The established boundary, a refusal, or an indeterminate result, with
        the gates and the reasons the report renders.

    """
    checked = _judged(request, candidates, facts, parent)
    serving = _serving(checked)
    commits = _preferred(serving)
    match commits:
        case (commit,):
            return _established(request, facts, serving[commit], commit)
        case (_, *_):
            return _ambiguous(_originals(checked), _gates(checked), checked, commits)
        case _:
            return _refusal(_originals(checked), _gates(checked), checked)


def apply_collection_faults(
    assessment: Assessment, faults: cabc.Sequence[str], *, capped: bool = False
) -> Assessment:
    """Return the assessment a collection fault forces, if it forces one.

    A fault means the evidence set is not known to be complete, so a refusal
    cannot be read as "nothing in this repository names a boundary" and the run
    answers that it could not tell instead. An established boundary survives a
    source that could not answer: its candidate passed every gate it needed, and
    a fault in a source that neither checked nor unchecked it cannot make the
    answer wrong.

    A set cut at the candidate bound is not that case. Truncation removed
    candidates rather than failing to read them, so the strongest rank present
    among the survivors may not be the strongest the repository holds, and two
    candidates at one rank may have been one candidate too many. An established
    answer therefore does not survive it, and the run answers that it could not
    tell.

    Parameters
    ----------
    assessment : Assessment
        What the assessment made of the evidence that was collected.
    faults : collections.abc.Sequence[str]
        What each source that could not answer reported.
    capped : bool, optional
        Whether the candidate set was cut at the collection bound.

    Returns
    -------
    Assessment
        The assessment, or the indeterminate result the faults force.

    """
    if capped:
        return _faulted(assessment, faults)
    if isinstance(assessment, Established) or not faults:
        return assessment
    return _faulted(assessment, faults)


def _faulted(assessment: Assessment, faults: cabc.Sequence[str]) -> Indeterminate:
    """Return the "could not tell" result an incomplete evidence set forces.

    What changes is the verdict and not the evidence it was read from: the
    candidates and the gates are carried over from whatever the assessment
    held. An established result contributes the support that carried it, which
    is the candidate list its own report renders, and no reasons — it reached
    none. A refusal or an indeterminate result contributes both, with the
    faults reported ahead of the reasons they undermine.

    Parameters
    ----------
    assessment : Assessment
        What the assessment made of the evidence that was collected.
    faults : collections.abc.Sequence[str]
        What each source that could not answer reported, or the reason the
        candidate set was cut.

    Returns
    -------
    Indeterminate
        The result to report in place of the assessment.

    """
    match assessment:
        case Established(support=support, gates=gates):
            return Indeterminate(candidates=support, gates=gates, reasons=tuple(faults))
        case (
            Unresolved(candidates=candidates, gates=gates, reasons=reasons)
            | Indeterminate(candidates=candidates, gates=gates, reasons=reasons)
        ):
            return Indeterminate(
                candidates=candidates,
                gates=gates,
                reasons=tuple(faults) + reasons,
            )
