"""Interpret publication outcomes at the writer's single re-raise boundary.

Primary publication and recovery return explicit values. This adapter chooses
ordinary success, a recovered-publication warning, or an error. It alone adds
restoration status and static notes while preserving original exception identity,
arguments and cause. Message construction remains in the rendering module.
"""

from __future__ import annotations

import typing as typ

from git_donkey import (
    stack_record_ports,
    stack_record_publication,
    stack_record_refresh_messages,
)


def finish_publication(
    outcome: stack_record_publication.PublicationOutcome,
) -> stack_record_ports.RefreshWarning | None:
    """Choose the caller result for a completed primary transaction.

    Parameters
    ----------
    outcome : PublicationOutcome
        Explicit publication, failure and restoration state.

    Returns
    -------
    RefreshWarning | None
        Recovered-publication warning, or ordinary committed success.

    Raises
    ------
    StackRecordError
        Original error after known incomplete publication.
    StackRecordPublicationUncertainError
        Unknown publication, retaining the original failure as its cause.
    KeyboardInterrupt
        Original write or recovery cancellation with any required static note.

    """
    match outcome:
        case stack_record_publication.CommittedPublication(failure=failure):
            warning = (
                stack_record_ports.RefreshWarning.PUBLICATION_RECOVERED
                if failure is not None
                else None
            )
        case stack_record_publication.UnknownPublication():
            message = stack_record_refresh_messages.unverified_text()
            raise stack_record_ports.StackRecordPublicationUncertainError(
                message
            ) from outcome.failure
        case stack_record_publication.IncompletePublication():
            raise_original_failure(outcome.failure, restoration=outcome.restoration)
        case stack_record_publication.InterruptedPublication():
            raise_original_failure(
                outcome.failure,
                restoration=outcome.restoration,
                publication_state=outcome.state,
            )
        case _:
            typ.assert_never(outcome)
    return warning


def raise_original_failure(
    failure: stack_record_ports.StackRecordError | KeyboardInterrupt,
    *,
    restoration: stack_record_ports.RestorationState | None,
    publication_state: stack_record_publication.PublicationState | None = None,
) -> typ.NoReturn:
    """Attach explicit diagnostics once and raise the original failure unchanged.

    Parameters
    ----------
    failure : StackRecordError | KeyboardInterrupt
        Original error whose identity, arguments and cause are preserved.
    restoration : RestorationState | None
        Explicit repair result, or none when no result was obtained.
    publication_state : PublicationState | None, optional
        Verified state selecting static publication guidance from the renderer.

    Raises
    ------
    StackRecordError
        Original record error with any explicit restoration status attached.
    KeyboardInterrupt
        Original interruption with any required static diagnostic notes.

    """
    if restoration is not None:
        complete = restoration is stack_record_ports.RestorationState.COMPLETE
        if isinstance(failure, stack_record_ports.StackRecordError):
            failure.restoration_complete = complete
        if not complete:
            failure.add_note(stack_record_refresh_messages.restoration_note())
    note = stack_record_refresh_messages.publication_note(publication_state)
    if note is not None:
        failure.add_note(note)
    raise failure
