"""Publish a primary refresh and return its explicit recovery outcome.

Only this unit performs the anchor compare-and-swap, pending marker and primary
configuration publication under the caller's lock. Recovery remains inside the
same primary transaction. It returns typed outcomes without raising decisions,
message rendering or completion-clock access. Optional completion annotation is
a separate operation invoked only after the caller accepts an ordinary commit.
"""

from __future__ import annotations

import collections.abc as cabc
import dataclasses
import typing as typ

from git import GitCommandError

from git_donkey import (
    stack_record_faults,
    stack_record_git,
    stack_record_ports,
    stack_record_publication,
    stack_record_refresh_messages,
)

if typ.TYPE_CHECKING:
    from git_donkey import stack_records


@dataclasses.dataclass(frozen=True, slots=True)
class PrimaryPublication:
    """Only the operations that publish one already-bound primary record.

    Parameters
    ----------
    write_anchor : collections.abc.Callable
        Perform the bound anchor compare-and-swap.
    mark_pending : collections.abc.Callable
        Publish an invalid marker before changing configuration fields.
    write_values : collections.abc.Callable
        Write selected values for the already-bound record.

    """

    write_anchor: cabc.Callable[[], None]
    mark_pending: cabc.Callable[[], None]
    write_values: cabc.Callable[[cabc.Mapping[stack_record_git.RecordKey, str]], None]


def publish_locked(
    publisher: PrimaryPublication,
    recovery: stack_record_publication.RecordRecovery,
    record: stack_records.StackRecord,
    values: cabc.Mapping[stack_record_git.RecordKey, str],
) -> stack_record_publication.PublicationOutcome:
    """Publish primary evidence or return its explicit failure and repair state.

    Parameters
    ----------
    publisher : PrimaryPublication
        Bound publication operations whose caller holds the shared lock.
    recovery : RecordRecovery
        Read and rollback operations for the same locked record.
    record : StackRecord
        Expected primary record with no completion annotation.
    values : collections.abc.Mapping[RecordKey, str]
        Validated primary configuration values.

    Returns
    -------
    PublicationOutcome
        Committed, incomplete, unknown or interrupted state. No outcome attaches
        diagnostics to the original failure or accesses a completion clock.

    """
    try:
        previous = _capture_previous(recovery, record.branch)
    except (stack_record_ports.StackRecordError, KeyboardInterrupt) as failure:
        return stack_record_publication.failed_publication(
            failure, state=stack_record_publication.PublicationState.INCOMPLETE
        )
    attempted = False
    try:
        publisher.write_anchor()
        publisher.mark_pending()
        primary = dict(values)
        evidence = primary.pop(stack_record_git.RecordKey.EVIDENCE)
        publisher.write_values(primary)
        attempted = True
        publisher.write_values({stack_record_git.RecordKey.EVIDENCE: evidence})
    except stack_record_ports.StackRecordConflictError as failure:
        return stack_record_publication.IncompletePublication(failure)
    except (stack_record_ports.StackRecordError, KeyboardInterrupt) as failure:
        if attempted:
            return stack_record_publication.resolve_primary_failure(
                recovery, record, previous, failure
            )
        return _restore_failure(recovery, previous, failure)
    return stack_record_publication.CommittedPublication()


def _capture_previous(
    recovery: stack_record_publication.RecordRecovery, branch: str
) -> cabc.Mapping[str, str] | cabc.Sequence[tuple[str, str]]:
    """Translate Git capture failure before any primary mutation begins."""
    try:
        return recovery.capture()
    except GitCommandError as failure:
        message = stack_record_refresh_messages.capture_refusal_text(
            branch, stack_record_faults.git_failure(failure)
        )
        raise stack_record_ports.StackRecordError(message) from failure


def _restore_failure(
    recovery: stack_record_publication.RecordRecovery,
    previous: cabc.Mapping[str, str] | cabc.Sequence[tuple[str, str]],
    failure: stack_record_ports.StackRecordError | KeyboardInterrupt,
) -> stack_record_publication.PublicationOutcome:
    """Restore known incomplete work without mutating its original failure."""
    try:
        restoration = stack_record_faults.report_restoration(
            complete=recovery.restore(previous)
        )
    except KeyboardInterrupt as interrupted:
        return stack_record_publication.InterruptedPublication(interrupted)
    return stack_record_publication.failed_publication(
        failure,
        state=stack_record_publication.PublicationState.INCOMPLETE,
        restoration=restoration,
    )


def restore_configuration(
    previous: cabc.Mapping[str, str] | cabc.Sequence[tuple[str, str]],
    *,
    unset: cabc.Callable[[str], None],
    add: cabc.Callable[[str, str], None],
    can_publish: bool,
) -> bool:
    """Restore captured fields while keeping failures visibly malformed.

    Parameters
    ----------
    previous : collections.abc.Mapping | collections.abc.Sequence
        Previously stored configuration, including repeated values.
    unset : collections.abc.Callable
        Remove one bound record key.
    add : collections.abc.Callable
        Restore one value of a bound record key.
    can_publish : bool
        Whether restoration of the anchor succeeded.

    Returns
    -------
    bool
        Whether the anchor and every configuration restoration step succeeded.
        False leaves evidence unpublished after an incomplete restoration.

    """
    configured: dict[str, tuple[str, ...]] = {}
    entries = previous.items() if isinstance(previous, cabc.Mapping) else previous
    for key, value in entries:
        configured[key] = (*configured.get(key, ()), value)
    for key in stack_record_git.RecordKey:
        if key is stack_record_git.RecordKey.EVIDENCE and not can_publish:
            break
        restored = _restore_key(key.value, configured.get(key.value, ()), unset, add)
        can_publish = restored and can_publish
    return can_publish


def _restore_key(
    key: str,
    values: tuple[str, ...],
    unset: cabc.Callable[[str], None],
    add: cabc.Callable[[str, str], None],
) -> bool:
    """Attempt one key's restoration without publishing a later evidence field."""
    try:
        unset(key)
    except (GitCommandError, stack_record_ports.StackRecordError):
        return False
    restored = True
    for value in values:
        try:
            add(key, value)
        except (GitCommandError, stack_record_ports.StackRecordError):
            restored = False
    return restored
