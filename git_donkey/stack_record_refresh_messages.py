"""Present typed refresh publication outcomes at the adapter boundary.

Recovery policy reports commit state without user-facing messages. This module
translates that state into existing warning text, uncertainty errors and static
cancellation notes. It performs no record reads, writes or observations.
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


def present_publication_failure(
    state: PublicationState,
    failure: stack_record_ports.StackRecordError | KeyboardInterrupt,
) -> stack_record_ports.RefreshWarning:
    """Translate recovery state while preserving the original failure contract.

    Parameters
    ----------
    state : PublicationState
        Recovery policy's observed primary commit state.
    failure : StackRecordError | KeyboardInterrupt
        Original publication failure, retained for incomplete or cancelled work.

    Returns
    -------
    stack_record_ports.RefreshWarning
        Typed degraded success after a confirmed commit with a lost acknowledgement.

    Raises
    ------
    StackRecordError
        Original error after known incomplete publication.
    StackRecordPublicationUncertainError
        If an ordinary failure has an unknown publication outcome.
    KeyboardInterrupt
        Original cancellation, with static commit-state guidance when available.

    """
    if state is PublicationState.INCOMPLETE:
        raise failure
    if isinstance(failure, KeyboardInterrupt):
        failure.add_note(
            "Primary record was committed"
            if state is PublicationState.COMMITTED
            else _UNVERIFIED
        )
        raise failure
    if state is PublicationState.COMMITTED:
        return stack_record_ports.RefreshWarning.PUBLICATION_RECOVERED
    raise stack_record_ports.StackRecordPublicationUncertainError(
        _UNVERIFIED
    ) from failure
