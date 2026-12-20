"""Publish refresh completion metadata within the Git writer's mutation lock.

The primary record update and its completion annotation share one rollback
boundary. A reader observing the primary update before its annotation sees an
unbounded observation and cannot infer that an integration occurred afterwards.
``stack_writes`` invokes this transaction with the record lock already held.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import typing as typ

from git import GitCommandError

from git_donkey import stack_record_faults, stack_record_git, stack_record_ports

if typ.TYPE_CHECKING:
    import collections.abc as cabc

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
    write_values : collections.abc.Callable
        Write selected configuration values for the supplied record.
    restore : collections.abc.Callable
        Restore the captured configuration and expected anchor after failure.
    completion_clock : collections.abc.Callable | None, optional
        Read the UTC completion observation, defaulting to the host clock.

    """

    capture: cabc.Callable[[], cabc.Mapping[str, str] | cabc.Sequence[tuple[str, str]]]
    write_anchor: cabc.Callable[[], None]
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
    """Publish a primary refresh and its completion bound under the held lock.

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
        If capture, writing or completion fails. Partial writes are rolled back.
    StackRecordConflictError
        If the anchor changed before the primary write.
    KeyboardInterrupt
        After rolling back an interrupted update.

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
        writer.write_values(record, values)
        _complete_refresh(writer, record)
    except stack_record_ports.StackRecordConflictError:
        raise
    except (stack_record_ports.StackRecordError, KeyboardInterrupt):
        writer.restore(previous)
        raise


def _complete_refresh(
    writer: RefreshTransaction,
    record: stack_records.StackRecord,
) -> None:
    """Annotate the already written record with its primary-write upper bound."""
    if record.recorded_at is None:
        return
    end = _capture_completion(writer, record.recorded_at)
    completed = dataclasses.replace(record, recorded_until=end)
    value = stack_record_git.record_values(completed)[
        stack_record_git.RecordKey.EVIDENCE
    ]
    writer.write_values(completed, {stack_record_git.RecordKey.EVIDENCE: value})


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
