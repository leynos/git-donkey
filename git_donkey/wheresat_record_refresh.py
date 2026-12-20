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
    stack_record_faults,
    stack_record_ports,
    stack_records,
    wheresat_collect,
    wheresat_records,
)
from git_donkey.wheresat_errors import (
    ExpectedOldMismatchError,
    ExpectedOldRequiredError,
    ExpectedOldWithoutAnchorError,
    WheresatUsageError,
)
from git_donkey.wheresat_write_trace import observe

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_RECORD_OPERATION: typ.Final[observability.Operation] = "stack_record_write"
"""Operation a record a run refreshes is recorded under."""

_NOTHING_TO_RECORD: typ.Final = (
    "nothing was recorded: the run established no boundary to record"
)
"""Warning for a recording run whose evidence established nothing."""

_UNATTESTED_TO_RECORD: typ.Final = (
    "nothing was recorded: the boundary rests on derived evidence, and only an "
    "attested claim is written back"
)
"""Warning for a recording run whose boundary no deliberate statement carries."""


def refresh_record(
    assessment: wheresat_records.Assessment,
    *,
    expected: str | None,
    context: wheresat_collect.CollectionContext,
    records_factory: cabc.Callable[[], stack_record_ports.StackRecordRefresher],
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
    records_factory : collections.abc.Callable[[], StackRecordRefresher]
        Builds the record writer the refresh is put through. The factory is
        invoked only once the assessment and expectations allow a write.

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
                records_factory=records_factory,
            )
            return (warning,) if warning is not None else ()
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
    records_factory: cabc.Callable[[], stack_record_ports.StackRecordRefresher],
) -> str | None:
    """Write the established boundary into the branch's stack record."""
    branch = context.request.branch
    existing = _recorded(branch, context=context)
    try:
        anchor = context.records.anchor(branch)
    except stack_record_ports.StackRecordError as exc:
        observe(_RECORD_OPERATION, "rejected", error_kind="stack_record_malformed")
        message = (
            f"the anchor for {branch!r} cannot be read, so it "
            f"cannot be refreshed: {exc}"
        )
        raise WheresatUsageError(message) from exc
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
    return _write_record(record, expected_old, existing, records=records_factory())


def _recorded(
    branch: str, *, context: wheresat_collect.CollectionContext
) -> stack_records.StackRecord:
    """Return the record ``branch`` has, which a refresh replaces."""
    try:
        record = context.observed_record
        if record is None:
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
        case stack_records.RecordMalformed(reason=detail):
            observe(_RECORD_OPERATION, "rejected", error_kind="stack_record_malformed")
            reason = (
                f"the stack record for {branch!r} cannot be read, so it "
                f"cannot be refreshed: {detail}"
            )
            raise WheresatUsageError(reason)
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
        raise ExpectedOldRequiredError(branch, anchor)
    if anchor is None:
        observe(_RECORD_OPERATION, "rejected", error_kind="stack_record_conflict")
        raise ExpectedOldWithoutAnchorError(branch)
    if anchor != expected:
        observe(_RECORD_OPERATION, "rejected", error_kind="stack_record_conflict")
        raise ExpectedOldMismatchError(branch, anchor, expected)
    return expected


def _write_record(
    record: stack_records.StackRecord,
    expected_old: str,
    existing: stack_records.StackRecord,
    *,
    records: stack_record_ports.StackRecordRefresher,
) -> str | None:
    """Write ``record`` through the injected record writer."""
    observe(_RECORD_OPERATION, "started")
    with observability.get_recorder().span(_RECORD_OPERATION):
        try:
            warning = records.refresh(record, expected_old, expected_record=existing)
        except stack_record_ports.StackRecordPublicationUncertainError as exc:
            observe(
                _RECORD_OPERATION,
                "failure",
                error_kind="stack_record_publication_unverified",
            )
            message = (
                "the refresh publication outcome could not be verified. "
                "Inspect the record before retrying"
            )
            raise WheresatUsageError(message) from exc
        except stack_record_ports.StackRecordConflictError as exc:
            observe(_RECORD_OPERATION, "failure", error_kind="stack_record_conflict")
            msg = f"the record for {record.branch!r} could not be refreshed: {exc}"
            raise WheresatUsageError(msg) from exc
        except (stack_record_ports.StackRecordError, ValueError) as exc:
            observe(
                _RECORD_OPERATION,
                "failure",
                error_kind=stack_record_faults.refusal_kind(exc),
            )
            msg = f"the record for {record.branch!r} could not be written: {exc}"
            raise WheresatUsageError(msg) from exc
    observe(
        _RECORD_OPERATION,
        "unavailable" if warning is not None else "success",
        error_kind="stack_record_completion_unavailable"
        if warning is not None
        else None,
    )
    return warning


def _attested(support: cabc.Sequence[wheresat_records.Establishing]) -> bool:
    """Return whether a deliberate statement carries the boundary."""
    for candidate in support:
        match candidate:
            case wheresat_records.AttestedCandidate():
                return True
    return False
