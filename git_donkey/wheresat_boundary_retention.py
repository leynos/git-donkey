"""Keep a reported boundary alive under a durable ref when no other ref does.

A boundary that only this run's own refs reach would be collected by a later
pruning garbage collection, so it is written under a ref of its own before it
is reported (INV-8). A boundary some other ref already reaches is left exactly
as it is: the ref count of the repository is part of what a run must not
change.
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git_donkey import wheresat_collect, wheresat_records
from git_donkey.wheresat_errors import WheresatGraphError, WheresatRefError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey.wheresat_ports import WheresatRefWriter


@dataclasses.dataclass(frozen=True, slots=True)
class Retention:
    """The assessment after a reachability check, and whether a writer is needed.

    Parameters
    ----------
    assessment : wheresat_records.Assessment
        The assessment to report, possibly replaced by an indeterminate result
        when reachability could not be determined or the boundary could not be
        retained.
    writer_needed : bool
        Whether a durable boundary ref still has to be written. A value of
        ``False`` can accompany an ``Indeterminate`` assessment: when the
        reachability question itself could not be answered, no writer call is
        made and the run reports that it could not tell rather than writing a
        ref it cannot justify.

    """

    assessment: wheresat_records.Assessment
    writer_needed: bool


def inspect_retention(
    context: wheresat_collect.CollectionContext,
    assessment: wheresat_records.Assessment,
) -> Retention:
    """Check whether ``assessment`` needs a durable boundary ref written.

    Only an established boundary can need retaining: an unresolved or already
    indeterminate result has no boundary to keep alive. An established
    boundary whose reachability cannot be checked becomes indeterminate, with
    ``writer_needed`` set to ``False`` so the caller neither retains an
    unjustified boundary nor reports the original established answer.

    Parameters
    ----------
    context : wheresat_collect.CollectionContext
        The run's inputs, whose graph answers the reachability question.
    assessment : wheresat_records.Assessment
        The assessment to inspect.

    Returns
    -------
    Retention
        The assessment to report and whether a writer is needed for it.

    """
    match assessment:
        case wheresat_records.Established():
            try:
                reaches = context.graph.is_reachable_from_durable_ref(
                    assessment.old_base
                )
            except WheresatGraphError as exc:
                return Retention(
                    _indeterminate(
                        assessment,
                        f"cannot tell whether the boundary is retained: {exc}",
                    ),
                    writer_needed=False,
                )
            return Retention(assessment, writer_needed=not reaches)
        case _:
            return Retention(assessment, writer_needed=False)


def retain_boundary(
    assessment: wheresat_records.Assessment,
    *,
    context: wheresat_collect.CollectionContext,
    writer_factory: cabc.Callable[[], WheresatRefWriter],
) -> wheresat_records.Assessment:
    """Return the assessment with its boundary retained, if it needs retaining.

    An assessment that does not need a durable ref is returned unchanged. When
    one is needed and the writer refuses or cannot name the branch's ref, the
    established boundary is replaced by an indeterminate result describing the
    refusal, so a boundary that could be collected is never reported as
    established.

    Parameters
    ----------
    assessment : wheresat_records.Assessment
        The assessment whose boundary may need retaining.
    context : wheresat_collect.CollectionContext
        The run's inputs, passed to the reachability check and supplying the
        branch whose boundary is retained.
    writer_factory : collections.abc.Callable[[], wheresat_ports.WheresatRefWriter]
        Builds the ref writer used to retain the boundary. The factory is
        invoked only when a durable ref actually has to be written.

    Returns
    -------
    wheresat_records.Assessment
        The assessment, with ``durable_ref`` set when this call retained the
        boundary, or an indeterminate result when retention could not be
        established.

    """
    decision = inspect_retention(context, assessment)
    if not decision.writer_needed:
        return decision.assessment
    match decision.assessment:
        case wheresat_records.Established():
            branch = context.request.branch
            try:
                ref = writer_factory().retain_boundary(
                    branch, decision.assessment.old_base
                )
            except (WheresatRefError, ValueError) as exc:
                return _indeterminate(
                    decision.assessment,
                    f"the boundary could not be retained: {exc}",
                )
            return dataclasses.replace(decision.assessment, durable_ref=ref)
        case _:
            return decision.assessment


def _indeterminate(
    assessment: wheresat_records.Established, reason: str
) -> wheresat_records.Indeterminate:
    """Return the indeterminate result a run that cannot keep its answer reports."""
    return wheresat_records.Indeterminate(
        candidates=tuple(assessment.support),
        gates=assessment.gates,
        reasons=(reason,),
    )
