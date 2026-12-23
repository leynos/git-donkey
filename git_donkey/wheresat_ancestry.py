"""Plan ancestry questions from completed boundary evidence without repository access.

Initial questions cover candidate ancestry, recovered parent heads and shared
landing state. Follow-up questions consult the same chronology rule as Gate 8
only to select necessary target reads; the gates retain verdict ownership.
Question order, shared fault scope and candidate tiers are preserved when pairs
repeat. :mod:`git_donkey.wheresat_facts` executes these plans through graph ports
and passes completed answers back for the optional ordering phase.
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git_donkey import wheresat_ordering
from git_donkey.wheresat_records import (
    Ancestry,
    EvidenceTier,
    GateOutcome,
    is_record_kind,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey.wheresat_collect import CollectedEvidence
    from git_donkey.wheresat_records import BoundaryRequest, ParentPullRequest


@dataclasses.dataclass(frozen=True, slots=True)
class AncestryQuestion:
    """One ordered ancestry question and the fault scope it concerns.

    Parameters
    ----------
    left : str
        Potential ancestor commit.
    right : str
        Potential descendant commit.
    tier : EvidenceTier | None, optional
        Strongest candidate tier, or no tier for a shared question.
    boundaries : tuple[str, ...], optional
        Recorded boundaries affected by a follow-up ordering fault.
    """

    left: str
    right: str
    tier: EvidenceTier | None = None
    boundaries: tuple[str, ...] = ()


def initial_questions(
    request: BoundaryRequest,
    parent: ParentPullRequest | None,
    evidence: CollectedEvidence,
    tiered: cabc.Sequence[tuple[str, EvidenceTier]],
) -> tuple[AncestryQuestion, ...]:
    """Return every ordered ancestry question the gates will read.

    One pair per candidate is asked against the child tip, because every
    candidate must lie on the child's history. The parent head and the
    integration commit are asked about only when the run recovered them, and
    the integration commit is only asked about a candidate a stack record named,
    because gate 8's second clause is about a record's claim.

    A question about a candidate carries that candidate's strongest evidence
    tier, so a failed query for an inferred candidate cannot displace an
    attested boundary. Questions about shared landing state and the recorded
    commit carry no tier and stay conservative.

    Parameters
    ----------
    request : BoundaryRequest
        The child tip and target being assessed.
    parent : ParentPullRequest | None
        Resolved parent integration, when available.
    evidence : CollectedEvidence
        Completed candidate and shared record values.
    tiered : Sequence[tuple[str, EvidenceTier]]
        Distinct candidate commits with their strongest tiers, in evidence order.

    Returns
    -------
    tuple[AncestryQuestion, ...]
        Ordered questions, deduplicated with the first occurrence kept so the
        report's reasons read in the order they arose.

    """
    child_tip = request.child_tip
    questions = [AncestryQuestion(commit, child_tip, tier) for commit, tier in tiered]
    questions.extend(_parent_head_questions(evidence, tiered))
    questions.extend(_shared_ancestry_questions(request, parent, evidence, tiered))
    return _deduplicated_questions(questions)


def _parent_head_questions(
    evidence: CollectedEvidence,
    tiered: cabc.Sequence[tuple[str, EvidenceTier]],
) -> tuple[AncestryQuestion, ...]:
    """Return each candidate's question against the recovered parent head."""
    if evidence.parent_head is None:
        return ()
    head = evidence.parent_head.commit
    return tuple(AncestryQuestion(commit, head, tier) for commit, tier in tiered)


def _shared_ancestry_questions(
    request: BoundaryRequest,
    parent: ParentPullRequest | None,
    evidence: CollectedEvidence,
    tiered: cabc.Sequence[tuple[str, EvidenceTier]],
) -> tuple[AncestryQuestion, ...]:
    """Return landing and recorded-from questions, which carry no candidate tier."""
    questions: list[AncestryQuestion] = []
    landed = parent.landed if parent is not None else None
    if landed is not None:
        questions.append(AncestryQuestion(landed, request.target))
        tier_by_commit = dict(tiered)
        questions.extend(
            AncestryQuestion(one.commit, landed, tier_by_commit[one.commit])
            for one in evidence.candidates
            if is_record_kind(one.kind)
        )
    child_tip = request.child_tip
    if evidence.recorded_from is not None and evidence.recorded_from != child_tip:
        questions.append(AncestryQuestion(evidence.recorded_from, child_tip))
    return tuple(questions)


def _deduplicated_questions(
    questions: cabc.Sequence[AncestryQuestion],
) -> tuple[AncestryQuestion, ...]:
    """Return questions in order, keeping the first position of each pair.

    A pair can be both a candidate's question and a shared landing or
    recorded-from question. When any use is shared, the pair carries no
    candidate tier, so a shared failure remains conservative rather than
    inheriting the tier of whichever candidate happened to be listed first.

    Returns
    -------
    tuple[AncestryQuestion, ...]
        The deduplicated questions, with any pair shared by an untiered use
        kept untiered at its first position.
    """
    unique: list[AncestryQuestion] = []
    positions: dict[tuple[str, str], int] = {}
    for question in questions:
        pair = (question.left, question.right)
        if pair not in positions:
            positions[pair] = len(unique)
            unique.append(question)
        elif question.tier is None:
            unique[positions[pair]] = AncestryQuestion(question.left, question.right)
    return tuple(unique)


def ordering_questions(
    parent: ParentPullRequest | None,
    evidence: CollectedEvidence,
    answers: cabc.Mapping[tuple[str, str], Ancestry],
) -> tuple[AncestryQuestion, ...]:
    """Select necessary ordering questions without judging gates or reading ports.

    Parameters
    ----------
    parent : ParentPullRequest | None
        Resolved integration commit and authoritative integration time.
    evidence : CollectedEvidence
        Recorded target, observation interval and candidate values.
    answers : Mapping[tuple[str, str], Ancestry]
        Completed initial answers; this mapping is never mutated.

    Returns
    -------
    tuple[AncestryQuestion, ...]
        At most one unasked target query scoped to recorded boundaries. A
        proven earlier integration needs no query; missing or overlapping
        chronology permits inclusion evidence without deciding a verdict.
    """
    merged = parent.merge_instant if parent else None
    if (
        wheresat_ordering.integration_time_outcome(
            evidence.recorded_at, evidence.recorded_until, merged
        )
        is GateOutcome.PASSED
    ):
        return ()
    target = evidence.recorded_target
    landed = parent.landed if parent is not None else None
    if target is None or landed is None:
        return ()
    if target == landed:
        return ()
    if not _missing_record_boundary(evidence, answers, landed):
        return ()
    if (landed, target) in answers:
        return ()
    boundaries = tuple(
        sorted({one.commit for one in evidence.candidates if is_record_kind(one.kind)})
    )
    return (AncestryQuestion(landed, target, boundaries=boundaries),)


def _missing_record_boundary(
    evidence: CollectedEvidence,
    answers: cabc.Mapping[tuple[str, str], Ancestry],
    landed: str,
) -> bool:
    """Check whether a completed query excludes a recorded boundary."""
    return any(
        is_record_kind(one.kind)
        and answers.get((one.commit, landed)) is Ancestry.NOT_ANCESTOR
        for one in evidence.candidates
    )
