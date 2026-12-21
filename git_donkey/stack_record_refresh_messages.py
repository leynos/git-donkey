"""Present typed refresh publication outcomes at the adapter boundary.

Recovery policy reports commit state without user-facing messages. This module
renders existing warning text and static publication-state guidance. The caller
result boundary decides whether to raise or return. Rendering performs no record
reads, writes, exception mutations or observations.
"""

from __future__ import annotations

from git_donkey import stack_record_ports
from git_donkey.stack_record_publication import PublicationState

_UNVERIFIED = (
    "the refresh publication outcome could not be verified. "
    "Inspect the record before retrying"
)
_COMPLETION = "the refresh was committed but completion metadata could not be confirmed"
_RECOVERED = (
    "the primary refresh was confirmed committed after a write error. "
    "Completion metadata is unavailable"
)
_WARNINGS = {
    stack_record_ports.RefreshWarning.COMPLETION_UNCONFIRMED: _COMPLETION,
    stack_record_ports.RefreshWarning.PUBLICATION_RECOVERED: _RECOVERED,
}


def warning_text(warning: stack_record_ports.RefreshWarning) -> str:
    """Render a typed committed refresh state for the caller.

    Parameters
    ----------
    warning : stack_record_ports.RefreshWarning
        Typed state returned by the refresh port.

    Returns
    -------
    str
        Static operator guidance containing no exception diagnostics.

    """
    return _WARNINGS[warning]


def unverified_text() -> str:
    """Return static guidance for an unknown publication outcome.

    Returns
    -------
    str
        Operator guidance containing no failed probe diagnostic.

    """
    return _UNVERIFIED


def publication_note(state: PublicationState | None) -> str | None:
    """Render optional cancellation guidance without deciding control flow.

    Parameters
    ----------
    state : PublicationState | None
        Completed publication observation, or none for interrupted recovery.

    Returns
    -------
    str | None
        Static committed or unknown guidance, or no additional note.

    """
    if state is PublicationState.COMMITTED:
        return "Primary record was committed"
    return _UNVERIFIED if state is PublicationState.UNKNOWN else None


def capture_refusal_text(branch: str, reason: str) -> str:
    """Render a failed pre-publication configuration query.

    Parameters
    ----------
    branch : str
        Bound branch whose configuration could not be captured.
    reason : str
        Existing Git diagnostic for operator presentation.

    Returns
    -------
    str
        Existing capture-refusal text, with no exception or control-flow policy.

    """
    return f"cannot capture the stack record for {branch!r}: {reason}"


def restoration_note() -> str:
    """Return static guidance for an incomplete rollback.

    Returns
    -------
    str
        Operator guidance containing no failed-repair diagnostic.

    """
    return "Rollback incomplete. Inspect the stack record before retrying."


def error_text(error: BaseException) -> str:
    """Render a primary diagnostic and any typed restoration guidance.

    Parameters
    ----------
    error : BaseException
        Original failure whose arguments and cause remain unchanged.

    Returns
    -------
    str
        Original diagnostic with static guidance only for incomplete repair.

    """
    original = str(error)
    if (
        isinstance(error, stack_record_ports.StackRecordError)
        and error.restoration_complete is False
    ):
        return f"{original}. {restoration_note()}"
    return original
