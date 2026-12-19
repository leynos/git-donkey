"""Keep a reported boundary alive under a durable ref when no other ref does.

A boundary that only this run's own refs reach would be collected by the next
``git gc --prune=now``, so it is written under a ref of its own before it is
reported (INV-8). A boundary some other ref already reaches is left exactly as
it is: the ref count of the repository is part of what a run must not change.
"""

from __future__ import annotations

import dataclasses

from git_donkey import wheresat_collect, wheresat_records, wheresat_refs
from git_donkey.wheresat_errors import WheresatGraphError


@dataclasses.dataclass(frozen=True, slots=True)
class Retention:
    """The assessment after a reachability check, and whether a writer is needed."""

    assessment: wheresat_records.Assessment
    writer_needed: bool


def inspect_retention(
    context: wheresat_collect.CollectionContext,
    assessment: wheresat_records.Assessment,
) -> Retention:
    """Check whether ``assessment`` needs a durable boundary ref written."""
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
    writer: wheresat_refs.WheresatRefWriter,
) -> wheresat_records.Assessment:
    """Return the assessment with its boundary retained, if it needs retaining."""
    decision = inspect_retention(context, assessment)
    if not decision.writer_needed:
        return decision.assessment
    match decision.assessment:
        case wheresat_records.Established():
            branch = context.request.branch
            try:
                ref = writer.retain_boundary(branch, decision.assessment.old_base)
            except (wheresat_refs.WheresatRefError, ValueError) as exc:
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
