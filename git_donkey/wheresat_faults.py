"""One question the repository could not answer, and how strong it could have been.

A fault is what a collection rung reports when its question went unanswered.
Two facts about it decide what the verdict may say next: its class, which the
operator records, and the tier of the evidence its source could have produced,
which decides whether the answer it might have carried could outrank a boundary
another source already established.

The tier is the reason this is a module of its own rather than a field on a
collector result. The policy reads it, the collector writes it, and the tier
comparison beside it is the one rule both have to agree on, so it lives where
neither has to import the other: :mod:`git_donkey.wheresat_collect` builds
faults, :mod:`git_donkey.wheresat_policy` weighs them, and this is the
vocabulary they share.

A source that does not name a tier is read as able to outrank anything. The
forge, the record reader's parent head, and the gate pass each report faults
of their own and none of them is a rung whose kind fixes a tier; a source whose
reach is unknown may be the one that would have overturned the answer, so the
conservative reading is that it could.
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git_donkey.wheresat_records import (
    TIERS,
    Assessment,
    Established,
    EvidenceKind,
    EvidenceTier,
    Indeterminate,
    Unresolved,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey.wheresat_errors import FailureClass

_RANK: typ.Final = {
    EvidenceTier.ATTESTED: 0,
    EvidenceTier.DERIVED: 1,
    EvidenceTier.INFERRED: 2,
}
"""How the tiers compare, where a lower number is the stronger evidence."""


@dataclasses.dataclass(frozen=True, slots=True)
class Fault:
    """A question the repository could not answer, and how strong it could be.

    Parameters
    ----------
    reason : str
        Why the question went unanswered, in the operator's words.
    error_kind : FailureClass
        The bounded class of the failure, in the domain's own vocabulary. The
        orchestrator maps it to the recorder's label where it records one.
    boundaries : tuple[str, ...], optional
        Known boundaries affected by the query. Empty means unrestricted.
        Independent same-boundary proof survives a scoped read failure.
    tier : EvidenceTier | None, optional
        The strongest evidence the failed source could have produced, or
        ``None`` when the source is not one whose reach this version ranks.

    """

    reason: str
    error_kind: FailureClass
    tier: EvidenceTier | None = None
    boundaries: tuple[str, ...] = ()


def unranked(reasons: cabc.Iterable[str]) -> tuple[Fault, ...]:
    """Return prose faults as faults with no tier this package can name.

    The parent head and the candidate bound are not evidence rungs: they carry
    no kind whose tier could say what a failure could have named. They are
    tagged with no tier, which the policy reads as able to outrank anything —
    the conservative answer for a source whose reach is unknown.

    Returns
    -------
    tuple[Fault, ...]
        One untiered fault per prose reason.

    """
    return tuple(Fault(reason, "graph_read_failed") for reason in reasons)


def record_fault(reason: str) -> Fault:
    """Return a fault of the stack-record rung, tagged as the evidence it carries.

    A record is attested evidence whether it was written at birth or refreshed,
    so a record that cannot be read is a fault that could have named an attested
    boundary: it must be able to overturn one.

    Returns
    -------
    Fault
        The fault, tagged as attested evidence.

    """
    return Fault(
        reason,
        "stack_record_malformed",
        tier=TIERS[EvidenceKind.STACK_RECORD_BIRTH],
    )


def strongest_tier(kinds: cabc.Iterable[EvidenceKind]) -> EvidenceTier:
    """Return the strongest tier among the evidence ``kinds`` name.

    When one commit carries candidates of more than one kind, the fault that
    could have named it is weighed by the strongest evidence the commit could
    have supplied: a source that might have attested that commit is not made
    weaker because an inferred source happened to name it too.

    Parameters
    ----------
    kinds : collections.abc.Iterable[EvidenceKind]
        The evidence kinds that named one commit.

    Returns
    -------
    EvidenceTier
        The tier of the strongest of them.

    """
    return min((TIERS[kind] for kind in kinds), key=_RANK.__getitem__)


def weakest_tier(kinds: cabc.Iterable[EvidenceKind]) -> EvidenceTier:
    """Return the weakest tier among the evidence ``kinds`` name.

    A boundary carried by two corroborating kinds is only as strong as the
    weaker of them: a fault at that tier could have been the pairing the
    corroboration lacked. So the comparison is against the weakest, not the
    strongest, of the evidence that established the answer.

    Parameters
    ----------
    kinds : collections.abc.Iterable[EvidenceKind]
        The evidence kinds in the established support.

    Returns
    -------
    EvidenceTier
        The tier of the least strong of them.

    """
    return max((TIERS[kind] for kind in kinds), key=_RANK.__getitem__)


def could_outrank(fault: Fault, *, weakest: EvidenceTier) -> bool:
    """Return whether ``fault`` could have named a boundary at least as strong.

    A fault whose tier is the weakest support's or stronger could have named
    the same commit or a rival to it, so an establishment resting on that
    support cannot stand. A fault whose tier is unknown is read the same way,
    because a source whose reach is unknown might have named the strongest
    boundary there is.

    Parameters
    ----------
    fault : Fault
        One source's report of a question it could not answer.
    weakest : EvidenceTier
        Tier of the weakest evidence in the established support.

    Returns
    -------
    bool
        Whether the fault could have outranked the answer.

    """
    if fault.tier is None:
        return True
    return _RANK[fault.tier] <= _RANK[weakest]


def apply_collection_faults(
    assessment: Assessment,
    faults: cabc.Sequence[Fault | str],
    *,
    capped: bool = False,
) -> Assessment:
    """Return the assessment a collection fault forces, if it forces one.

    A fault means the evidence set is not known to be complete, so a refusal
    cannot be read as "nothing in this repository names a boundary" and the run
    answers that it could not tell instead.

    An established boundary survives a fault only when the failed source could
    not have named a boundary at least as strong as the one selected. A source
    that could at most have produced inferred or derived evidence, where the
    answer rests on attested evidence, says nothing the answer rested on: the
    evidence it would have added would have ranked below the answer, so it could
    not have changed it. A fault whose tier is the selected support's tier or
    stronger — including a fault whose tier is unknown — could have named the
    same commit or a rival to it, so the run answers that it could not tell. The
    comparison is against the weakest tier in the support, because a support
    that needed two corroborating kinds is only as strong as its evidence, and
    an equal-tier fault could have been the pairing the corroboration lacked.

    A set cut at the candidate bound is not the tier case. Truncation removed
    candidates rather than failing to read them, so the strongest rank present
    among the survivors may not be the strongest the repository holds, and two
    candidates at one rank may have been one candidate too many. An established
    answer therefore does not survive it, and the run answers that it could not
    tell.

    Parameters
    ----------
    assessment : Assessment
        What the assessment made of the evidence that was collected.
    faults : collections.abc.Sequence[Fault | str]
        What each source that could not answer reported. A fault may carry the
        tier of the evidence its source could have produced; a bare string does
        not, and is read as able to outrank anything.
    capped : bool, optional
        Whether the candidate set was cut at the collection bound.

    Returns
    -------
    Assessment
        The assessment, or the indeterminate result the faults force.

    """
    if capped:
        return _faulted(assessment, faults)
    if not faults:
        return assessment
    match assessment:
        case Established() if _outranked(assessment, faults):
            return _faulted(assessment, faults)
        case Established():
            return assessment
        case _:
            return _faulted(assessment, faults)


def _outranked(assessment: Established, faults: cabc.Sequence[Fault | str]) -> bool:
    """Return whether any fault could have named a boundary as strong as the answer.

    A fault whose tier is at or above the weakest tier in the established
    support could have named an equal or stronger boundary, so the
    establishment cannot stand. A fault whose tier is strictly weaker could not,
    and neither can a fault whose tier is unknown be read as weaker: it might
    have named the strongest boundary there is.

    Returns
    -------
    bool
        Whether the answer must give way to what a failed source could have
        named.

    """
    weakest = weakest_tier(one.kind for one in assessment.support)
    return any(
        _reported_fault(fault, weakest=weakest)
        for fault in faults
        if not (isinstance(fault, Fault) and fault.boundaries == (assessment.old_base,))
    )


def _reported_fault(fault: Fault | str, *, weakest: EvidenceTier) -> bool:
    """Return whether one fault could have named a boundary at least as strong.

    A bare string is a fault whose tier is unknown, so it is read as able to
    outrank anything: it is what the forge, the record reader's parent head and
    the gate pass report, and none of them fixes a tier.

    Returns
    -------
    bool
        Whether the fault could have outranked an answer resting on
        ``weakest``.

    """
    if isinstance(fault, Fault):
        return could_outrank(fault, weakest=weakest)
    return True


def _faulted(
    assessment: Assessment, faults: cabc.Sequence[Fault | str]
) -> Indeterminate:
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
    faults : collections.abc.Sequence[Fault | str]
        What each source that could not answer reported, or the reason the
        candidate set was cut.

    Returns
    -------
    Indeterminate
        The result to report in place of the assessment.

    """
    reported = tuple(_fault_text(fault) for fault in faults)
    match assessment:
        case Established(support=support, gates=gates):
            return Indeterminate(candidates=support, gates=gates, reasons=reported)
        case (
            Unresolved(candidates=candidates, gates=gates, reasons=reasons)
            | Indeterminate(candidates=candidates, gates=gates, reasons=reasons)
        ):
            return Indeterminate(
                candidates=candidates,
                gates=gates,
                reasons=reported + reasons,
            )


def _fault_text(fault: Fault | str) -> str:
    """Return the prose a fault is reported with.

    Returns
    -------
    str
        The reason a fault carries, whether it arrived as a fault or as prose.

    """
    return fault.reason if isinstance(fault, Fault) else fault
