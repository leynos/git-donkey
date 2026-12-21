"""Read refresh inputs without formatting errors or emitting observations.

The command retains its observed record as the assessment's comparison token.
Reuse that value when present; otherwise ask the existing reader port. Anchor
reads remain separate, so an unavailable record never triggers a speculative
anchor query. Query failures propagate unchanged to the coordinator.
"""

from __future__ import annotations

import typing as typ

if typ.TYPE_CHECKING:
    from git_donkey import stack_records, wheresat_collect


def recorded_record(
    context: wheresat_collect.CollectionContext,
) -> stack_records.RecordResult:
    """Return the assessment's observed record or read it through its port.

    Parameters
    ----------
    context : wheresat_collect.CollectionContext
        Request, observed value and read-only record port.

    Returns
    -------
    stack_records.RecordResult
        The retained comparison token or the reader's current result.

    """
    if context.observed_record is not None:
        return context.observed_record
    return context.records.read(context.request.branch)


def record_anchor(context: wheresat_collect.CollectionContext) -> str | None:
    """Read the anchor through the existing record reader port.

    Parameters
    ----------
    context : wheresat_collect.CollectionContext
        Request and read-only record port.

    Returns
    -------
    str | None
        Current anchor object identity, or none when absent.

    """
    return context.records.anchor(context.request.branch)
