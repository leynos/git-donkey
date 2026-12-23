"""Expose publication and restoration outcomes before caller presentation.

Recovery returns committed, incomplete, unknown or interrupted result variants
without mutating the original failure. The writer's outer result boundary owns
raising and attaching diagnostics. Existing real Git suites retain the stored
record, cancellation, rollback and lost-acknowledgement contracts.
"""

from __future__ import annotations

import dataclasses
from unittest import mock

import pytest

from git_donkey import (
    stack_record_faults,
    stack_record_git,
    stack_record_ports,
    stack_record_publication,
    stack_record_refresh,
    stack_record_refresh_result,
    stack_records,
)


@dataclasses.dataclass(slots=True)
class _Recovery:
    """Answer one publication probe and track attempted restoration."""

    state: bool | None
    restored: bool = False

    def capture(self) -> dict[str, str]:
        """Expose pending evidence only for a known incomplete publication."""
        if self.state is False:
            return {"stackbaseevidence": "stack-record-refreshed@"}
        return {
            key.value: value
            for key, value in stack_record_git.record_values(_record()).items()
        }

    def read_current(self) -> stack_records.RecordResult:
        """Supply the controlled publication state without a Git repository."""
        if self.state is None:
            message = "private probe failure"
            raise stack_record_ports.StackRecordError(message)
        return _record() if self.state else stack_records.RecordMalformed("pending")

    def restore(self, _previous: object, /) -> bool:
        """Track incomplete-publication restoration and report its refusal."""
        self.restored = True
        return False


def _record() -> stack_records.StackRecord:
    """Return the expected primary used by the controlled recovery port."""
    return stack_records.StackRecord(
        "child",
        stack_records.StackParent("parent", None),
        "0" * 40,
        "1" * 40,
        stack_records.EVIDENCE_BIRTH,
    )


@pytest.mark.parametrize("state", [True, False, None])
@pytest.mark.parametrize("interrupt", [False, True])
def test_recovery_returns_a_typed_outcome_without_mutating_the_failure(
    *, state: bool | None, interrupt: bool
) -> None:
    """A result carries failure and restoration state without raising or formatting."""
    port = _Recovery(state=state)
    message = "original primary failure"
    failure = (
        KeyboardInterrupt(message)
        if interrupt
        else stack_record_ports.StackRecordError(message)
    )
    outcome = stack_record_publication.resolve_primary_failure(
        port, _record(), {}, failure
    )
    if isinstance(failure, stack_record_ports.StackRecordError):
        assert failure.restoration_complete is None, (
            "recovery does not mutate error presentation state"
        )
    assert not hasattr(failure, "__notes__"), (
        "recovery does not attach user-facing diagnostics"
    )
    expected_type = (
        stack_record_publication.InterruptedPublication
        if interrupt
        else {
            True: stack_record_publication.CommittedPublication,
            False: stack_record_publication.IncompletePublication,
            None: stack_record_publication.UnknownPublication,
        }[state]
    )
    assert isinstance(outcome, expected_type), (
        "the outcome variant states the caller's next decision"
    )
    assert outcome.failure is failure, (
        "the typed outcome retains the original failure identity"
    )
    assert port.restored is (state is False), (
        "only known incomplete publication can restore"
    )


@pytest.mark.parametrize("complete", [False, True])
def test_restoration_reporting_does_not_change_the_supplied_error(
    *, complete: bool
) -> None:
    """Observability cannot change an exception's diagnostic contract."""
    message = "original failure"
    failure = stack_record_ports.StackRecordError(message)
    result = stack_record_faults.report_restoration(complete=complete)
    assert failure.restoration_complete is None, (
        "reporting does not attach restoration status"
    )
    assert not hasattr(failure, "__notes__"), "reporting does not add operator notes"
    expected = (
        stack_record_ports.RestorationState.COMPLETE
        if complete
        else stack_record_ports.RestorationState.INCOMPLETE
    )
    assert result is expected, "reporting returns explicit restoration state"


def test_ordinary_primary_commit_returns_success_without_a_recovery_warning() -> None:
    """The typed result distinguishes normal commit from recovered acknowledgement."""
    outcome = stack_record_publication.CommittedPublication()
    assert outcome.failure is None, "an ordinary primary has no acknowledgement failure"
    assert stack_record_refresh_result.finish_publication(outcome) is None, (
        "ordinary commit keeps its existing successful result"
    )


def test_interrupted_probe_returns_cancellation_without_mutating_it() -> None:
    """An interrupted probe reports its own failure and performs no rollback."""
    port = _Recovery(state=True)
    original_message = "original write failure"
    original = stack_record_ports.StackRecordError(original_message)
    interruption_message = "interrupted probe"
    interruption = KeyboardInterrupt(interruption_message)
    with mock.patch.object(_Recovery, "read_current", side_effect=interruption):
        outcome = stack_record_publication.resolve_primary_failure(
            port, _record(), {}, original
        )
    assert isinstance(outcome, stack_record_publication.InterruptedPublication), (
        "probe cancellation has an explicit result variant"
    )
    assert outcome.failure is interruption, (
        "the newest cancellation retains its identity"
    )
    assert outcome.state is None, "no completed probe invents a publication state"
    assert not port.restored, "an interrupted probe cannot justify rollback"
    assert not hasattr(interruption, "__notes__"), (
        "recovery attaches no presentation notes"
    )
    with pytest.raises(KeyboardInterrupt) as caught:
        stack_record_refresh_result.finish_publication(outcome)
    assert caught.value is interruption, (
        "the outer boundary raises the same interruption"
    )
    assert not hasattr(interruption, "__notes__"), (
        "the boundary retains the interrupted-probe contract"
    )


def test_primary_publication_returns_an_ordinary_committed_outcome() -> None:
    """A normal primary transaction returns state before any completion operation."""
    record = _record()
    recovery = _Recovery(state=True)
    publisher = stack_record_refresh.PrimaryPublication(
        write_anchor=lambda: None,
        mark_pending=lambda: None,
        write_values=lambda _values: None,
    )
    outcome = stack_record_refresh.publish_locked(
        publisher, recovery, record, stack_record_git.record_values(record)
    )
    assert isinstance(outcome, stack_record_publication.CommittedPublication), (
        "an ordinary primary reports the committed variant"
    )
    assert outcome.failure is None, (
        "no recovery warning is needed for an ordinary commit"
    )
    assert not recovery.restored, "successful publication cannot invoke rollback"
