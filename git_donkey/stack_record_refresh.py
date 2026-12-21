"""Commit refreshed records before optional completion annotation.

The invalid marker guards identity field updates until one start-only evidence
write publishes the successful primary record. That write is the point of no
return. Completion is sampled afterwards and annotated under the held lock as
best-effort metadata. Ordinary annotation errors return a safe warning without
rolling back the committed primary. Cancellation propagates after commit while
preserving its successful record. Before commit, an explicit restoration
outcome reaches the original failure and bounded recorder rather than being
discarded inside repair helpers.
"""

from __future__ import annotations

import collections.abc as cabc
import dataclasses
import datetime as dt
import typing as typ

from git import GitCommandError

from git_donkey import (
    stack_record_faults,
    stack_record_git,
    stack_record_ports,
    stack_record_refresh_messages,
)
from git_donkey.stack_record_publication import resolve_primary_failure

if typ.TYPE_CHECKING:
    from git_donkey import stack_records


@dataclasses.dataclass(frozen=True, slots=True)
class RefreshTransaction:
    """Git writer operations bound to one locked refresh.

    Parameters
    ----------
    capture : collections.abc.Callable
        Read the previous configuration before any write.
    write_anchor : collections.abc.Callable
        Perform the primary anchor compare-and-swap.
    mark_pending : collections.abc.Callable
        Publish an invalid evidence marker before changing configuration.
    write_values : collections.abc.Callable
        Write selected configuration values for the supplied record.
    restore : collections.abc.Callable
        Restore captured state and report whether every step completed.
    read_current : collections.abc.Callable
        Fresh record read for checking uncertain publication under the held lock.
    completion_clock : collections.abc.Callable
        Explicit UTC completion clock bound at writer composition.

    """

    capture: cabc.Callable[[], cabc.Mapping[str, str] | cabc.Sequence[tuple[str, str]]]
    write_anchor: cabc.Callable[[], None]
    mark_pending: cabc.Callable[[], None]
    write_values: cabc.Callable[
        [stack_records.StackRecord, cabc.Mapping[stack_record_git.RecordKey, str]], None
    ]
    restore: cabc.Callable[
        [cabc.Mapping[str, str] | cabc.Sequence[tuple[str, str]]], bool
    ]
    read_current: cabc.Callable[[], stack_records.RecordResult]
    completion_clock: cabc.Callable[[], dt.datetime]


def refresh_locked(
    writer: RefreshTransaction,
    record: stack_records.StackRecord,
    values: cabc.Mapping[stack_record_git.RecordKey, str],
) -> stack_record_ports.RefreshWarning | None:
    """Commit primary evidence, then optionally annotate its completion bound.

    Parameters
    ----------
    writer : RefreshTransaction
        Bound operations whose caller holds the shared mutation lock.
    record : StackRecord
        Primary refresh with the observation captured before lock admission.
    values : collections.abc.Mapping[RecordKey, str]
        Validated primary configuration values.

    Returns
    -------
    stack_record_ports.RefreshWarning | None
        Typed committed state for caller presentation, or ordinary success.

    Raises
    ------
    StackRecordPublicationUncertainError
        If final acknowledgement fails and publication cannot be verified.
    StackRecordError
        If capturing prior state or publishing primary evidence fails.
        Pre-commit rollback is attempted before reporting the failure.
    StackRecordConflictError
        If the anchor changed before the primary write.
    KeyboardInterrupt
        Known incomplete publication attempts rollback. Cancellation after
        commit or during recovery preserves possible publication and propagates.

    """
    try:
        previous = writer.capture()
    except GitCommandError as exc:
        message = (
            f"cannot capture the stack record for {record.branch!r}: "
            f"{stack_record_faults.git_failure(exc)}"
        )
        raise stack_record_ports.StackRecordError(message) from exc
    publication_attempted = False
    try:
        writer.write_anchor()
        writer.mark_pending()
        primary = dict(values)
        evidence = primary.pop(stack_record_git.RecordKey.EVIDENCE)
        writer.write_values(record, primary)
        publication_attempted = True
        writer.write_values(record, {stack_record_git.RecordKey.EVIDENCE: evidence})
    except stack_record_ports.StackRecordConflictError:
        raise
    except (stack_record_ports.StackRecordError, KeyboardInterrupt) as exc:
        if publication_attempted:
            state = resolve_primary_failure(writer, record, previous, exc)
            return stack_record_refresh_messages.present_publication_failure(state, exc)
        restored = writer.restore(previous)
        stack_record_faults.report_restoration(exc, complete=restored)
        raise

    return _annotate_completion(writer, record)


def _annotate_completion(
    writer: RefreshTransaction,
    record: stack_records.StackRecord,
) -> stack_record_ports.RefreshWarning | None:
    """Best-effort annotation after the primary commit, without rollback."""
    if record.recorded_at is None:
        return None
    try:
        end = _capture_completion(writer, record.recorded_at)
        completed = dataclasses.replace(record, recorded_until=end)
        value = stack_record_git.record_values(completed)[
            stack_record_git.RecordKey.EVIDENCE
        ]
        writer.write_values(completed, {stack_record_git.RecordKey.EVIDENCE: value})
    except (stack_record_ports.StackRecordError, ValueError):
        return stack_record_ports.RefreshWarning.COMPLETION_UNCONFIRMED
    return None


def _capture_completion(
    writer: RefreshTransaction,
    started: dt.datetime,
) -> dt.datetime:
    """Require a successful UTC clock read before publishing a completion bound."""
    try:
        end = writer.completion_clock()
        valid = end.utcoffset() == dt.timedelta(0) and end >= started
    except Exception as exc:
        message = f"cannot capture refresh completion: {exc}"
        raise stack_record_ports.StackRecordError(message) from exc
    if not valid:
        message = "the refresh completion clock must be UTC and follow its start"
        raise stack_record_ports.StackRecordError(message)
    return end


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
