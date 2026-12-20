"""Compare typed refresh intervals with forge integration observations.

Gate 8 and the ancestry query planner share this pure decision. UTC clocks are
assumed synchronized. A refresh starts before lock admission and completes
after its primary write. An integration overlapping that interval cannot be
ordered. A legacy start without completion cannot prove a later integration.
"""

from __future__ import annotations

import typing as typ

from git_donkey.wheresat_records import GateOutcome, OrderingUncertainty

if typ.TYPE_CHECKING:
    import datetime as dt


def integration_time_outcome(
    start: dt.datetime | None,
    end: dt.datetime | None,
    merged: dt.datetime | None,
) -> GateOutcome:
    """Infer integration order relative to a refresh under synchronized clocks.

    Parameters
    ----------
    start : datetime.datetime | None
        UTC refresh start, captured before lock admission.
    end : datetime.datetime | None
        UTC upper bound captured after the primary write.
    merged : datetime.datetime | None
        Validated forge integration instant.

    Returns
    -------
    GateOutcome
        Passed for a strictly earlier integration, failed for a strictly later
        integration, or indeterminate for missing or overlapping observations.

    Examples
    --------
    >>> integration_time_outcome(None, None, None).value
    'indeterminate'

    """
    if start is None or merged is None:
        return GateOutcome.INDETERMINATE
    lower = start.replace(microsecond=0)
    observed = merged.replace(microsecond=0)
    if end is not None and end < start:
        return GateOutcome.INDETERMINATE
    if observed < lower:
        return GateOutcome.PASSED
    if end is None:
        return GateOutcome.INDETERMINATE
    upper = end.replace(microsecond=0)
    return GateOutcome.FAILED if observed > upper else GateOutcome.INDETERMINATE


def integration_time_uncertainty(
    start: dt.datetime | None,
    end: dt.datetime | None,
    merged: dt.datetime | None,
) -> OrderingUncertainty | None:
    """Name the bounded cause when typed observations cannot establish order.

    Parameters
    ----------
    start : datetime.datetime | None
        Validated refresh start observation.
    end : datetime.datetime | None
        Validated optional completion observation.
    merged : datetime.datetime | None
        Validated optional forge observation.

    Returns
    -------
    OrderingUncertainty | None
        Incomplete for missing or reversed bounds, overlapping for observations
        within the same interval or second, or none for an established order.

    """
    if integration_time_outcome(start, end, merged) is not GateOutcome.INDETERMINATE:
        return None
    if start is None or end is None:
        return "incomplete"
    if merged is None or end < start:
        return "incomplete"
    return "overlapping"
