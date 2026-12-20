"""Commit refreshed records before optional completion annotation.

The invalid marker guards identity field updates until one start-only evidence
write publishes the successful primary record. That write is the point of no
return. Completion is sampled afterwards and annotated under the held lock as
best-effort metadata. Annotation errors never roll back the committed primary.
Cancellation propagates after commit while preserving its successful record.
"""

from __future__ import annotations

import collections.abc as cabc
import dataclasses
import datetime as dt
import typing as typ

from git import GitCommandError

from git_donkey import stack_record_faults, stack_record_git, stack_record_ports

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
        Restore the captured configuration and expected anchor after failure.
    completion_clock : collections.abc.Callable | None, optional
        Read the UTC completion observation, defaulting to the host clock.

    """

    capture: cabc.Callable[[], cabc.Mapping[str, str] | cabc.Sequence[tuple[str, str]]]
    write_anchor: cabc.Callable[[], None]
    mark_pending: cabc.Callable[[], None]
    write_values: cabc.Callable[
        [stack_records.StackRecord, cabc.Mapping[stack_record_git.RecordKey, str]], None
    ]
    restore: cabc.Callable[
        [cabc.Mapping[str, str] | cabc.Sequence[tuple[str, str]]], None
    ]
    completion_clock: cabc.Callable[[], dt.datetime] | None = None


def refresh_locked(
    writer: RefreshTransaction,
    record: stack_records.StackRecord,
    values: cabc.Mapping[stack_record_git.RecordKey, str],
) -> None:
    """Commit primary evidence, then optionally annotate its completion bound.

    Parameters
    ----------
    writer : RefreshTransaction
        Bound operations whose caller holds the shared mutation lock.
    record : StackRecord
        Primary refresh with the observation captured before lock admission.
    values : collections.abc.Mapping[RecordKey, str]
        Validated primary configuration values.

    Raises
    ------
    StackRecordError
        If capturing prior state or publishing primary evidence fails.
        Pre-commit rollback is attempted before reporting the failure.
    StackRecordConflictError
        If the anchor changed before the primary write.
    KeyboardInterrupt
        Before commit, after attempting rollback. After commit, the successful
        primary is preserved and cancellation propagates without rollback.

    """
    try:
        previous = writer.capture()
    except GitCommandError as exc:
        message = (
            f"cannot capture the stack record for {record.branch!r}: "
            f"{stack_record_faults.git_failure(exc)}"
        )
        raise stack_record_ports.StackRecordError(message) from exc
    try:
        writer.write_anchor()
        writer.mark_pending()
        primary = dict(values)
        evidence = primary.pop(stack_record_git.RecordKey.EVIDENCE)
        writer.write_values(record, primary)
        writer.write_values(record, {stack_record_git.RecordKey.EVIDENCE: evidence})
    except stack_record_ports.StackRecordConflictError:
        raise
    except (stack_record_ports.StackRecordError, KeyboardInterrupt):
        writer.restore(previous)
        raise

    _annotate_completion(writer, record)


def _annotate_completion(
    writer: RefreshTransaction,
    record: stack_records.StackRecord,
) -> None:
    """Best-effort annotation after the primary commit, without rollback."""
    if record.recorded_at is None:
        return
    try:
        end = _capture_completion(writer, record.recorded_at)
        completed = dataclasses.replace(record, recorded_until=end)
        value = stack_record_git.record_values(completed)[
            stack_record_git.RecordKey.EVIDENCE
        ]
        writer.write_values(completed, {stack_record_git.RecordKey.EVIDENCE: value})
    except (stack_record_ports.StackRecordError, ValueError):
        return


def _capture_completion(
    writer: RefreshTransaction,
    started: dt.datetime,
) -> dt.datetime:
    """Require a successful UTC clock read before publishing a completion bound."""
    try:
        end = (
            writer.completion_clock()
            if writer.completion_clock
            else dt.datetime.now(dt.UTC)
        )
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
) -> None:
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
        except GitCommandError:
            restored = False
    return restored
