"""Annotate an already-committed refresh using optional completion evidence.

This unit receives only an explicit clock and an evidence-only writer. It has
no primary-publication, capture or restoration capability, so a failed optional
annotation cannot roll back the committed primary. Cancellation propagates.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import typing as typ

from git_donkey import stack_record_git, stack_record_ports

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey import stack_records


def annotate_completion(
    record: stack_records.StackRecord,
    *,
    clock: cabc.Callable[[], dt.datetime],
    write_evidence: cabc.Callable[[stack_records.StackRecord, str], None],
) -> stack_record_ports.RefreshWarning | None:
    """Attempt optional metadata after the caller accepts the primary commit.

    Parameters
    ----------
    record : StackRecord
        Successful primary record with no optimistic completion bound.
    clock : collections.abc.Callable[[], datetime.datetime]
        Explicit UTC completion observation.
    write_evidence : collections.abc.Callable
        Write only completion evidence for the supplied completed record.

    Returns
    -------
    RefreshWarning | None
        Unconfirmed-completion warning, or ordinary annotation success.

    Raises
    ------
    KeyboardInterrupt
        Original cancellation, without any primary rollback capability.

    """
    if record.recorded_at is None:
        return None
    try:
        end = _capture_completion(clock, record.recorded_at)
        completed = dataclasses.replace(record, recorded_until=end)
        value = stack_record_git.record_values(completed)[
            stack_record_git.RecordKey.EVIDENCE
        ]
        write_evidence(completed, value)
    except (stack_record_ports.StackRecordError, ValueError):
        return stack_record_ports.RefreshWarning.COMPLETION_UNCONFIRMED
    return None


def _capture_completion(
    clock: cabc.Callable[[], dt.datetime], started: dt.datetime
) -> dt.datetime:
    """Require a successful UTC clock read before publishing a completion bound."""
    try:
        end = clock()
        valid = end.utcoffset() == dt.timedelta(0) and end >= started
    except Exception as failure:
        message = f"cannot capture refresh completion: {failure}"
        raise stack_record_ports.StackRecordError(message) from failure
    if not valid:
        message = "the refresh completion clock must be UTC and follow its start"
        raise stack_record_ports.StackRecordError(message)
    return end
