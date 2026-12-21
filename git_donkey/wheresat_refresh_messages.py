"""Format refresh admission and write refusals for the command caller.

Record queries and write observation live in their own adapters. This module
only turns their typed results or exceptions into existing user-facing text;
it opens no repository, invokes no clock and records no observations.
"""

from __future__ import annotations

from git_donkey import stack_record_ports, stack_record_refresh_messages, stack_records
from git_donkey.wheresat_errors import WheresatUsageError

NOTHING_TO_RECORD = "nothing was recorded: the run established no boundary to record"
"""Warning for a recording run that established no boundary."""
UNATTESTED_TO_RECORD = (
    "nothing was recorded: the boundary rests on derived evidence, and only an "
    "attested claim is written back"
)
"""Warning when the established boundary lacks a deliberate attestation."""


def unreadable_record(
    branch: str, detail: str | stack_record_ports.StackRecordError
) -> WheresatUsageError:
    """Format a failed record query without reading or observing it.

    Parameters
    ----------
    branch : str
        Branch whose record could not be read.
    detail : str | StackRecordError
        Existing query diagnostic for the operator.

    Returns
    -------
    WheresatUsageError
        Refusal retaining the original query diagnostic.

    """
    return WheresatUsageError(
        f"the stack record for {branch!r} cannot be read, so it "
        f"cannot be refreshed: {detail}"
    )


def unavailable_record(
    branch: str, record: stack_records.RecordResult
) -> WheresatUsageError:
    """Format a stored state that cannot be refreshed.

    Parameters
    ----------
    branch : str
        Branch whose record is unavailable.
    record : stack_records.RecordResult
        Query result that failed refresh admission.

    Returns
    -------
    WheresatUsageError
        Existing operator guidance for the unavailable state.

    """
    match record:
        case stack_records.RecordMalformed():
            return unreadable_record(branch, record.reason)
        case stack_records.RecordAbsent():
            return WheresatUsageError(
                f"the branch {branch!r} has no stack record to refresh; a "
                "record is written when a branch is created from another "
                "with git donkey"
            )
    return WheresatUsageError(
        f"the stack record for {branch!r} cannot be read, so it cannot be refreshed"
    )


def unreadable_anchor(
    branch: str, error: stack_record_ports.StackRecordError
) -> WheresatUsageError:
    """Format a failed anchor query for the operator.

    Parameters
    ----------
    branch : str
        Branch whose anchor could not be read.
    error : StackRecordError
        Query error whose diagnostic is retained.

    Returns
    -------
    WheresatUsageError
        Existing refusal text with no query or observation side effects.

    """
    return WheresatUsageError(
        f"the anchor for {branch!r} cannot be read, so it cannot be refreshed: {error}"
    )


def write_refusal(
    branch: str, error: stack_record_ports.StackRecordError | ValueError
) -> WheresatUsageError:
    """Format a typed write failure independently of observation.

    Parameters
    ----------
    branch : str
        Branch whose refresh failed.
    error : StackRecordError | ValueError
        Original write failure, including any restoration guidance.

    Returns
    -------
    WheresatUsageError
        Existing command refusal, with safe text for unknown publication.

    """
    if isinstance(error, stack_record_ports.StackRecordPublicationUncertainError):
        return WheresatUsageError(stack_record_refresh_messages.unverified_text())
    action = (
        "refreshed"
        if isinstance(error, stack_record_ports.StackRecordConflictError)
        else "written"
    )
    diagnostic = stack_record_refresh_messages.error_text(error)
    return WheresatUsageError(
        f"the record for {branch!r} could not be {action}: {diagnostic}"
    )
