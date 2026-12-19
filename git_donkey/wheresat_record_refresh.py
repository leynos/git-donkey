"""Refresh the branch's shared stack record from an established boundary.

A record is written only from a claim: an attested boundary someone made on
purpose may be written back, while a boundary computed from surviving history
is not promoted into the record (INV-7). A run that established nothing, or
established only derived evidence, writes nothing and returns a warning naming
what was left unwritten.
"""

from __future__ import annotations

import typing as typ

from git_donkey import (
    observability,
    stack_record_ports,
    stack_records,
    stack_writes,
    wheresat_collect,
    wheresat_records,
)
from git_donkey.wheresat_errors import WheresatUsageError
from git_donkey.wheresat_write_trace import observe

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_RECORD_OPERATION: typ.Final[observability.Operation] = "stack_record_write"
"""Operation a record a run refreshes is recorded under."""

_NOTHING_TO_RECORD: typ.Final = (
    "nothing was recorded: the run established no boundary to record"
)
"""Warning for a ``--record`` run whose evidence established nothing."""

_UNATTESTED_TO_RECORD: typ.Final = (
    "nothing was recorded: the boundary rests on derived evidence, and only an "
    "attested claim is written back"
)
"""Warning for a ``--record`` run whose boundary no deliberate statement carries."""


def refresh_record(
    assessment: wheresat_records.Assessment,
    *,
    expected: str | None,
    context: wheresat_collect.CollectionContext,
    records: stack_writes.StackRecordWriter,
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
    records : stack_writes.StackRecordWriter
        The record writer the refresh is put through.

    Returns
    -------
    tuple[str, ...]
        One warning naming why nothing was recorded, or an empty tuple.

    Raises
    ------
    WheresatUsageError
        If the record could not be written for a reason the user can act on.

    """
    match assessment:
        case wheresat_records.Established(support=support) if _attested(support):
            _refresh(assessment, expected, context=context, records=records)
            return ()
        case wheresat_records.Established():
            observe(_RECORD_OPERATION, "rejected")
            return (_UNATTESTED_TO_RECORD,)
        case _:
            observe(_RECORD_OPERATION, "rejected")
            return (_NOTHING_TO_RECORD,)


def _refresh(
    assessment: wheresat_records.Established,
    expected: str | None,
    *,
    context: wheresat_collect.CollectionContext,
    records: stack_writes.StackRecordWriter,
) -> None:
    """Write the established boundary into the branch's stack record."""
    branch = context.request.branch
    existing = _recorded(branch, context=context)
    anchor = context.records.anchor(branch)
    expected_old = _expected_old(branch, anchor, expected)
    record = stack_records.StackRecord(
        branch=branch,
        parent=existing.parent,
        base=assessment.old_base,
        recorded_from=context.request.child_tip,
        evidence=stack_records.EVIDENCE_REFRESHED,
    )
    _write_record(record, expected_old, records=records)


def _recorded(
    branch: str, *, context: wheresat_collect.CollectionContext
) -> stack_records.StackRecord:
    """Return the record ``branch`` has, which a refresh replaces."""
    try:
        record = context.records.read(branch)
    except stack_record_ports.StackRecordError as exc:
        observe(_RECORD_OPERATION, "rejected", error_kind="stack_record_malformed")
        reason = (
            f"the stack record for {branch!r} cannot be read, so it "
            f"cannot be refreshed: {exc}"
        )
        raise WheresatUsageError(reason) from exc
    match record:
        case stack_records.StackRecord() as found:
            return found
        case stack_records.RecordAbsent():
            reason = (
                f"the branch {branch!r} has no stack record to refresh; a "
                "record is written when a branch is created from another "
                "with git donkey"
            )
        case _:
            reason = (
                f"the stack record for {branch!r} cannot be read, so it "
                "cannot be refreshed"
            )
    observe(_RECORD_OPERATION, "rejected")
    raise WheresatUsageError(reason)


def _expected_old(branch: str, anchor: str | None, expected: str | None) -> str:
    """Return the value the anchor ref must hold for the write to proceed."""
    if expected is None:
        if anchor is None:
            return ""
        observe(_RECORD_OPERATION, "rejected", error_kind="stack_record_conflict")
        msg = (
            f"an expected old object ID is required: the branch {branch!r} "
            f"already has a stack record whose anchor ref is {anchor}; pass "
            "--expected-old with that commit to replace it"
        )
        raise WheresatUsageError(msg)
    if anchor is None:
        observe(_RECORD_OPERATION, "rejected", error_kind="stack_record_conflict")
        msg = (
            f"--expected-old was given, but the branch {branch!r} has no "
            "stack-base ref; there is nothing to replace"
        )
        raise WheresatUsageError(msg)
    if anchor != expected:
        observe(_RECORD_OPERATION, "rejected", error_kind="stack_record_conflict")
        msg = (
            f"--expected-old does not match: the branch {branch!r} holds "
            f"{anchor}, not {expected}"
        )
        raise WheresatUsageError(msg)
    return expected


def _write_record(
    record: stack_records.StackRecord,
    expected_old: str,
    *,
    records: stack_writes.StackRecordWriter,
) -> None:
    """Write ``record`` through the injected record writer."""
    observe(_RECORD_OPERATION, "started")
    with observability.get_recorder().span(_RECORD_OPERATION):
        try:
            records.refresh(record, expected_old)
        except stack_record_ports.StackRecordConflictError as exc:
            observe(_RECORD_OPERATION, "failure", error_kind="stack_record_conflict")
            msg = f"the record for {record.branch!r} could not be refreshed: {exc}"
            raise WheresatUsageError(msg) from exc
        except (stack_record_ports.StackRecordError, ValueError) as exc:
            observe(_RECORD_OPERATION, "failure")
            msg = f"the record for {record.branch!r} could not be written: {exc}"
            raise WheresatUsageError(msg) from exc
    observe(_RECORD_OPERATION, "success")


def _attested(support: cabc.Sequence[wheresat_records.Establishing]) -> bool:
    """Return whether a deliberate statement carries the boundary."""
    for candidate in support:
        match candidate:
            case wheresat_records.AttestedCandidate():
                return True
    return False
