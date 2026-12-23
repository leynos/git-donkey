"""Resolve uncertain acknowledgement at the primary publication boundary.

Fresh record and marker reads distinguish committed, incomplete and unknown
outcomes under the writer's existing lock. Only a known incomplete publication
may be rolled back. Ordinary unavailable probes retain the original failure.
Cancellation during a probe is returned intact without rollback. Confirmed publication
after a reported Git error produces a safe warning. The narrow recovery port
exposes only capture, read and restore operations. The existing failure adapter
observes the read separately. Explicit result variants carry the original failure
and restoration state without mutating exceptions or deciding presentation.
"""

from __future__ import annotations

import dataclasses
import enum
import functools
import typing as typ

from git import GitCommandError

from git_donkey import stack_record_faults, stack_record_git, stack_record_ports
from git_donkey.stack_record_evidence import REFRESH_IN_PROGRESS

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey import stack_records


class RecordRecovery(typ.Protocol):
    """Read and restore an attempted publication without publishing new records."""

    def capture(self) -> cabc.Mapping[str, str] | cabc.Sequence[tuple[str, str]]:
        """Read the current raw record configuration."""

    def read_current(self) -> stack_records.RecordResult:
        """Read the current record with no stale configuration listing."""

    def restore(
        self, previous: cabc.Mapping[str, str] | cabc.Sequence[tuple[str, str]], /
    ) -> bool:
        """Restore captured state and report whether every step completed."""


class PublicationState(enum.Enum):
    """Observed commit state used to decide whether repair is safe."""

    COMMITTED = "committed"
    INCOMPLETE = "incomplete"
    UNKNOWN = "unknown"


@dataclasses.dataclass(frozen=True, slots=True)
class RecoveryOperations:
    """Read and restoration operations bound to one locked record.

    Parameters
    ----------
    capture : collections.abc.Callable
        Read raw configuration for the bound record.
    read_current : collections.abc.Callable
        Read the bound record without a stale listing.
    restore : collections.abc.Callable
        Restore captured state and return whether every step completed.

    """

    capture: cabc.Callable[[], cabc.Mapping[str, str] | cabc.Sequence[tuple[str, str]]]
    read_current: cabc.Callable[[], stack_records.RecordResult]
    restore: cabc.Callable[
        [cabc.Mapping[str, str] | cabc.Sequence[tuple[str, str]]], bool
    ]


@dataclasses.dataclass(frozen=True, slots=True)
class CommittedPublication:
    """A primary commit, optionally recovered after a failed acknowledgement.

    Parameters
    ----------
    failure : StackRecordError | None, optional
        Original acknowledgement failure, or none for an ordinary commit.

    """

    failure: stack_record_ports.StackRecordError | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class IncompletePublication:
    """A failed publication whose primary did not commit.

    Parameters
    ----------
    failure : StackRecordError
        Original failure retained for the caller to raise.
    restoration : RestorationState | None, optional
        Explicit repair result, or none when no restoration was needed.

    """

    failure: stack_record_ports.StackRecordError
    restoration: stack_record_ports.RestorationState | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class UnknownPublication:
    """A failed acknowledgement whose publication could not be verified.

    Parameters
    ----------
    failure : StackRecordError
        Original failure retained as the uncertainty error's cause.

    """

    failure: stack_record_ports.StackRecordError


@dataclasses.dataclass(frozen=True, slots=True)
class InterruptedPublication:
    """Cancellation with any verified publication and restoration state.

    Parameters
    ----------
    failure : KeyboardInterrupt
        Original interruption to raise unchanged at the caller boundary.
    state : PublicationState | None, optional
        Completed probe result, or none if the probe or repair was interrupted.
    restoration : RestorationState | None, optional
        Explicit repair result when a known incomplete write was restored.

    """

    failure: KeyboardInterrupt
    state: PublicationState | None = None
    restoration: stack_record_ports.RestorationState | None = None


type PublicationOutcome = (
    CommittedPublication
    | IncompletePublication
    | UnknownPublication
    | InterruptedPublication
)
"""Complete publication result presented only by the caller boundary."""


def failed_publication(
    failure: stack_record_ports.StackRecordError | KeyboardInterrupt,
    *,
    state: PublicationState | None,
    restoration: stack_record_ports.RestorationState | None = None,
) -> PublicationOutcome:
    """Represent failure and verified state without raising or formatting.

    Parameters
    ----------
    failure : StackRecordError | KeyboardInterrupt
        Original write failure or cancellation.
    state : PublicationState | None
        Verified state, or none after interrupted recovery.
    restoration : RestorationState | None, optional
        Explicit restoration outcome, when one was obtained.

    Returns
    -------
    PublicationOutcome
        Typed result retaining the original failure and any repair outcome.

    """
    if isinstance(failure, KeyboardInterrupt):
        return InterruptedPublication(failure, state, restoration)
    if state is PublicationState.COMMITTED:
        return CommittedPublication(failure)
    if state is PublicationState.INCOMPLETE:
        return IncompletePublication(failure, restoration)
    return UnknownPublication(failure)


def resolve_primary_failure(
    writer: RecordRecovery,
    record: stack_records.StackRecord,
    previous: cabc.Mapping[str, str] | cabc.Sequence[tuple[str, str]],
    failure: stack_record_ports.StackRecordError | KeyboardInterrupt,
) -> PublicationOutcome:
    """Probe and safely restore a failed publication, returning explicit state.

    Parameters
    ----------
    writer : RecordRecovery
        Bound read and restoration operations with the record lock held.
    record : StackRecord
        Expected primary record with no completion annotation.
    previous : collections.abc.Mapping | collections.abc.Sequence
        Previously stored configuration, used only for known incomplete writes.
    failure : StackRecordError | KeyboardInterrupt
        Original failure to retain without mutation or presentation.

    Returns
    -------
    PublicationOutcome
        Committed, incomplete, unknown or interrupted state for the caller.

    """
    try:
        state = stack_record_faults.observe_publication_probe(
            functools.partial(_publication_state, writer, record)
        )
        if state is False:
            restored = stack_record_faults.report_restoration(
                complete=writer.restore(previous)
            )
            return failed_publication(
                failure, state=PublicationState.INCOMPLETE, restoration=restored
            )
    except KeyboardInterrupt as interrupted:
        return InterruptedPublication(interrupted)
    observed = PublicationState.COMMITTED if state is True else PublicationState.UNKNOWN
    return failed_publication(failure, state=observed)


def _publication_state(
    writer: RecordRecovery,
    record: stack_records.StackRecord,
) -> bool | None:
    """Distinguish a committed primary, pending marker and unknown probe result."""
    try:
        if writer.read_current() == record:
            return True
        fields = stack_record_git.record_fields(writer.capture())
        if fields.evidence == REFRESH_IN_PROGRESS:
            return False
    except (stack_record_ports.StackRecordError, GitCommandError, ValueError):
        return None
    return None
