"""Resolve uncertain acknowledgement at the primary publication boundary.

Fresh record and marker reads distinguish committed, incomplete and unknown
outcomes under the writer's existing lock. Only a known incomplete publication
may be rolled back. Ordinary unavailable probes retain the original failure.
Cancellation during a probe propagates without rollback. Confirmed publication
after a reported Git error produces a safe warning. Recovery records only fixed
outcome labels and times its read through the existing observability adapter.
"""

from __future__ import annotations

import typing as typ

from git_donkey import observability, stack_record_git, stack_record_ports
from git_donkey.stack_record_evidence import REFRESH_IN_PROGRESS

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey import stack_records
    from git_donkey.stack_record_refresh import RefreshTransaction

_PUBLICATION_CONFIRMED = (
    "the primary refresh was confirmed committed after a write error. "
    "Completion metadata is unavailable"
)
_PUBLICATION_UNKNOWN = (
    "the refresh publication outcome could not be verified. "
    "Inspect the record before retrying"
)


def resolve_primary_failure(
    writer: RefreshTransaction,
    record: stack_records.StackRecord,
    previous: cabc.Mapping[str, str] | cabc.Sequence[tuple[str, str]],
    failure: stack_record_ports.StackRecordError | KeyboardInterrupt,
) -> str:
    """Resolve a failed acknowledgement while retaining published primary state.

    Parameters
    ----------
    writer : RefreshTransaction
        Bound writer operations with the record lock held.
    record : StackRecord
        Expected primary record with no completion annotation.
    previous : collections.abc.Mapping | collections.abc.Sequence
        Previously stored configuration used only for known incomplete writes.
    failure : StackRecordError | KeyboardInterrupt
        Original failure to preserve when completion is unknown or interrupted.

    Returns
    -------
    str
        A static warning when the failed acknowledgement is confirmed committed.

    Raises
    ------
    StackRecordError
        Original failure when the pending marker proves publication incomplete.
    StackRecordPublicationUncertainError
        If a reported write failure cannot be classified by the probe.
    KeyboardInterrupt
        Original write interruption with a safe publication note, or a new
        interruption of the probe, which propagates without rollback.

    """
    state = _observed_publication_state(writer, record)
    if state is False:
        writer.restore(previous)
        raise failure
    if isinstance(failure, KeyboardInterrupt):
        failure.add_note(
            "Primary record was committed" if state else _PUBLICATION_UNKNOWN
        )
        raise failure
    if state is True:
        return _PUBLICATION_CONFIRMED
    raise stack_record_ports.StackRecordPublicationUncertainError(
        _PUBLICATION_UNKNOWN
    ) from failure


def _observed_publication_state(
    writer: RefreshTransaction, record: stack_records.StackRecord
) -> bool | None:
    """Time the probe and observe its bounded result without consuming cancellation."""
    try:
        with observability.get_recorder().span("stack_record_recovery"):
            state = _publication_state(writer, record)
    except KeyboardInterrupt:
        _observe_recovery(state=None)
        raise
    _observe_recovery(state=state)
    return state


def _publication_state(
    writer: RefreshTransaction,
    record: stack_records.StackRecord,
) -> bool | None:
    """Distinguish a committed primary, pending marker and unknown probe result."""
    try:
        if writer.read_current() == record:
            return True
        fields = stack_record_git.record_fields(writer.capture())
        if fields.evidence == REFRESH_IN_PROGRESS:
            return False
    except Exception:  # ruff: ignore[blind-except] - preserve the original write failure
        return None
    return None


def _observe_recovery(*, state: bool | None) -> None:
    """Record only the bounded acknowledgement state, without repository values."""
    outcomes: dict[bool | None, observability.Outcome] = {
        True: "success",
        False: "rejected",
        None: "unverified",
    }
    observability.get_recorder().record(
        observability.Observation(
            operation="stack_record_recovery",
            outcome=outcomes[state],
            error_kind="stack_record_publication_unverified" if state is None else None,
        )
    )
