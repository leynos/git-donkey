"""Publish refresh completion metadata within the Git writer's mutation lock.

Primary fields, completion capture and final publication share one rollback
boundary. A reserved malformed marker guards every intermediate field state.
One final identity-bound evidence write exposes the complete interval. Failed
or interrupted completion leaves the marker in place until rollback succeeds.
``stack_writes`` invokes this transaction with the record lock already held.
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
        writer.mark_pending()
        primary = dict(values)
        evidence = primary.pop(stack_record_git.RecordKey.EVIDENCE)
        writer.write_values(record, primary)
        _publish_refresh(writer, record, evidence)
    except stack_record_ports.StackRecordConflictError:
        raise
    except (stack_record_ports.StackRecordError, KeyboardInterrupt):
        writer.restore(previous)
        raise


def _publish_refresh(
    writer: RefreshTransaction,
    record: stack_records.StackRecord,
    legacy_evidence: str,
) -> None:
    """Publish the final evidence only after every primary field and bound exist."""
    if record.recorded_at is None:
        writer.write_values(
            record, {stack_record_git.RecordKey.EVIDENCE: legacy_evidence}
        )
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
