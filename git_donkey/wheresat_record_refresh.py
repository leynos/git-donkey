"""Refresh the branch's shared stack record from an established boundary.

A record is written only from a claim: an attested boundary someone made on
purpose may be written back, while a boundary computed from surviving history
is not promoted into the record (INV-7). A run that established nothing, or
established only derived evidence, writes nothing and returns a warning naming
what was left unwritten. Queries, bounded write observations and presentation
are delegated to the separate wheresat_refresh adapters, while this coordinator
retains admission and expected-record decisions. Required writer capabilities
include the completion clock selected by command composition.
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git_donkey import (
    stack_record_ports,
    stack_record_refresh_messages,
    stack_records,
    wheresat_collect,
    wheresat_records,
    wheresat_refresh_messages,
    wheresat_refresh_observation,
    wheresat_refresh_queries,
)
from git_donkey.wheresat_errors import (
    ExpectedOldMismatchError,
    ExpectedOldRequiredError,
    ExpectedOldWithoutAnchorError,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import datetime as dt


@dataclasses.dataclass(frozen=True, slots=True)
class RefreshWriter:
    """Required capabilities for a command-side record refresh.

    Parameters
    ----------
    records_factory : collections.abc.Callable
        Lazily construct the write port after refresh admission succeeds.
    completion_clock : collections.abc.Callable[[], datetime.datetime]
        Required UTC clock selected once by command composition.

    """

    records_factory: cabc.Callable[[], stack_record_ports.StackRecordRefresher]
    completion_clock: cabc.Callable[[], dt.datetime]


def refresh_record(
    assessment: wheresat_records.Assessment,
    *,
    expected: str | None,
    context: wheresat_collect.CollectionContext,
    writer: RefreshWriter,
) -> tuple[str, ...]:
    """Refresh the branch's stack record, and say what was left unwritten.

    Parameters
    ----------
    assessment : wheresat_records.Assessment
        What the evidence made of the boundary.
    expected : str | None
        The expected old anchor value, already resolved.
    context : wheresat_collect.CollectionContext
        What the run resolved, and the readers a write may ask.
    writer : RefreshWriter
        Lazy record writer factory and explicit UTC completion clock. The
        factory is invoked only once assessment and expectations allow a write.

    Returns
    -------
    tuple[str, ...]
        Warnings for an unwritten record or unavailable post-commit metadata,
        or an empty tuple on ordinary success.

    Raises
    ------
    WheresatUsageError
        If the record could not be written for a reason the user can act on.

    """
    match assessment:
        case wheresat_records.Established(support=support) if _attested(support):
            warning = _refresh(
                assessment,
                expected,
                context=context,
                writer=writer,
            )
            return (
                (stack_record_refresh_messages.warning_text(warning),)
                if warning is not None
                else ()
            )
        case wheresat_records.Established():
            wheresat_refresh_observation.rejected()
            return (wheresat_refresh_messages.UNATTESTED_TO_RECORD,)
        case _:
            wheresat_refresh_observation.rejected()
            return (wheresat_refresh_messages.NOTHING_TO_RECORD,)


def _refresh(
    assessment: wheresat_records.Established,
    expected: str | None,
    *,
    context: wheresat_collect.CollectionContext,
    writer: RefreshWriter,
) -> stack_record_ports.RefreshWarning | None:
    """Write the established boundary into the branch's stack record."""
    branch = context.request.branch
    existing = _recorded(branch, context=context)
    try:
        anchor = wheresat_refresh_queries.record_anchor(context)
    except stack_record_ports.StackRecordError as exc:
        wheresat_refresh_observation.rejected("stack_record_malformed")
        raise wheresat_refresh_messages.unreadable_anchor(branch, exc) from exc
    expected_old = _expected_old(branch, anchor, expected)
    record = stack_records.StackRecord(
        branch=branch,
        parent=existing.parent,
        base=assessment.old_base,
        recorded_from=context.request.child_tip,
        evidence=stack_records.EVIDENCE_REFRESHED,
        recorded_target=context.request.target,
        recorded_at=context.refresh_time,
    )
    return _write_record(record, expected_old, existing, writer=writer)


def _recorded(
    branch: str, *, context: wheresat_collect.CollectionContext
) -> stack_records.StackRecord:
    """Return the record ``branch`` has, which a refresh replaces."""
    try:
        record = wheresat_refresh_queries.recorded_record(context)
    except stack_record_ports.StackRecordError as exc:
        wheresat_refresh_observation.rejected("stack_record_malformed")
        raise wheresat_refresh_messages.unreadable_record(branch, exc) from exc
    if isinstance(record, stack_records.StackRecord):
        return record
    wheresat_refresh_observation.rejected(
        "stack_record_malformed"
        if isinstance(record, stack_records.RecordMalformed)
        else None
    )
    raise wheresat_refresh_messages.unavailable_record(branch, record)


def _expected_old(branch: str, anchor: str | None, expected: str | None) -> str:
    """Return the value the anchor ref must hold for the write to proceed."""
    if expected is None:
        if anchor is None:
            return ""
        wheresat_refresh_observation.rejected("stack_record_conflict")
        raise ExpectedOldRequiredError(branch, anchor)
    if anchor is None:
        wheresat_refresh_observation.rejected("stack_record_conflict")
        raise ExpectedOldWithoutAnchorError(branch)
    if anchor != expected:
        wheresat_refresh_observation.rejected("stack_record_conflict")
        raise ExpectedOldMismatchError(branch, anchor, expected)
    return expected


def _write_record(
    record: stack_records.StackRecord,
    expected_old: str,
    existing: stack_records.StackRecord,
    *,
    writer: RefreshWriter,
) -> stack_record_ports.RefreshWarning | None:
    """Run the bound write, delegating observation and refusal formatting."""
    records = writer.records_factory()
    try:
        return wheresat_refresh_observation.observed_write(
            lambda: records.refresh(
                record,
                expected_old,
                expected_record=existing,
                completion_clock=writer.completion_clock,
            )
        )
    except (stack_record_ports.StackRecordError, ValueError) as exc:
        raise wheresat_refresh_messages.write_refusal(record.branch, exc) from exc


def _attested(support: cabc.Sequence[wheresat_records.Establishing]) -> bool:
    """Return whether a deliberate statement carries the boundary."""
    for candidate in support:
        match candidate:
            case wheresat_records.AttestedCandidate():
                return True
    return False
