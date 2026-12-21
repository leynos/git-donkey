"""Resolve uncertain acknowledgement at the primary publication boundary.

Fresh record and marker reads distinguish committed, incomplete and unknown
outcomes under the writer's existing lock. Only a known incomplete publication
may be rolled back. Ordinary unavailable probes retain the original failure.
Cancellation during a probe propagates without rollback. Confirmed publication
after a reported Git error produces a safe warning. The narrow recovery port
exposes only capture, read and restore operations. The existing failure adapter
observes the read separately; incomplete restoration remains visible on the
original error instead of being discarded by recovery policy.
"""

from __future__ import annotations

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


def resolve_primary_failure(
    writer: RecordRecovery,
    record: stack_records.StackRecord,
    previous: cabc.Mapping[str, str] | cabc.Sequence[tuple[str, str]],
    failure: stack_record_ports.StackRecordError | KeyboardInterrupt,
) -> PublicationState:
    """Resolve a failed acknowledgement while retaining published primary state.

    Parameters
    ----------
    writer : RecordRecovery
        Bound writer operations with the record lock held.
    record : StackRecord
        Expected primary record with no completion annotation.
    previous : collections.abc.Mapping | collections.abc.Sequence
        Previously stored configuration used only for known incomplete writes.
    failure : StackRecordError | KeyboardInterrupt
        Original failure to preserve when completion is unknown or interrupted.

    Returns
    -------
    PublicationState
        Observed commit state after any safe pre-commit restoration. The caller
        presents the outcome and retains the original failure or interruption.

    Raises
    ------
    KeyboardInterrupt
        A new interruption of the probe or repair, which propagates without
        optimistic rollback.

    """
    state = stack_record_faults.observe_publication_probe(
        functools.partial(_publication_state, writer, record)
    )
    if state is False:
        restored = writer.restore(previous)
        stack_record_faults.report_restoration(failure, complete=restored)
        return PublicationState.INCOMPLETE
    return PublicationState.COMMITTED if state is True else PublicationState.UNKNOWN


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
