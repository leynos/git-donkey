"""Bound successful record publication with optional UTC completion metadata.

Use real Git repositories to verify the primary commit point, optional
completion metadata and pre-commit rollback. Pair
these writer tests with Gate 8 interval cases so a squash overlapping a refresh
cannot acquire an invented before-or-after order from one sampled instant.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import typing as typ
from unittest import mock

import pytest

from git_donkey import stack_record_git, stack_record_ports, stack_records, stack_writes
from tests.unit.stack_store_helpers import (
    CHILD,
    advance,
    anchor,
    make_record,
    make_repo,
    make_writer,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from git import Repo

    from tests.observability_helpers import RecordingRecorder

_START = dt.datetime(2026, 9, 1, 9, 29, tzinfo=dt.UTC)
_END = dt.datetime(2026, 9, 1, 9, 31, tzinfo=dt.UTC)
_COMPLETION_WRITE = 3


def _new_case(
    tmp_path: Path,
) -> tuple[Repo, stack_records.StackRecord, stack_records.StackRecord]:
    """Prepare a refresh whose primary write moves both the anchor and record."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    old = make_record(CHILD, base)
    make_writer(repo).create(old)
    update = dataclasses.replace(
        old,
        base=advance(repo),
        evidence=stack_records.EVIDENCE_REFRESHED,
        recorded_target=base,
        recorded_at=_START,
    )
    return repo, old, update


def _completion_clock(
    repo: Repo,
    failure: str,
    *,
    observed: list[stack_records.RecordResult] | None = None,
) -> cabc.Callable[[], dt.datetime]:
    """Observe the primary write before returning or failing its upper bound."""

    def complete() -> dt.datetime:
        """Require primary records to expose no optimistic completion."""
        partial = make_writer(repo).read(CHILD)
        if observed is not None:
            observed.append(partial)
        assert isinstance(partial, stack_records.StackRecord), partial
        assert partial.recorded_until is None, (
            "the primary commit has no upper bound yet"
        )
        if failure == "clock":
            message = "completion clock unavailable"
            raise RuntimeError(message)
        return _END

    return complete


@contextlib.contextmanager
def _metadata_failure(
    failure: str, *, before_commit: bool = False
) -> cabc.Generator[None]:
    """Fail the selected primary or annotation write while allowing rollback."""
    original = stack_writes.GitStackRecordWriter._write_configuration
    calls = 0

    def write(
        store: stack_writes.GitStackRecordWriter,
        record: stack_records.StackRecord,
        values: cabc.Mapping[stack_record_git.RecordKey, str],
    ) -> None:
        """Inject the selected failure in the metadata update."""
        nonlocal calls
        calls += 1
        target = _COMPLETION_WRITE - 1 if before_commit else _COMPLETION_WRITE
        if calls == target:
            if failure == "metadata":
                message = "completion metadata unavailable"
                raise stack_record_ports.StackRecordError(message)
            if failure == "interrupt":
                raise KeyboardInterrupt
        original(store, record, values)

    with mock.patch.object(
        stack_writes.GitStackRecordWriter, "_write_configuration", write
    ):
        yield


def test_refresh_publishes_completion_after_the_primary_write(tmp_path: Path) -> None:
    """A completed record carries both bounds around its primary update."""
    repo, old, update = _new_case(tmp_path)
    writer = stack_writes.GitStackRecordWriter(repo)
    observed: list[stack_records.RecordResult] = []
    writer.refresh(
        update,
        old.base,
        expected_record=old,
        completion_clock=_completion_clock(repo, "none", observed=observed),
    )
    assert observed == [update], "the completion clock sees the complete new primary"
    actual = make_writer(repo).read(CHILD)
    assert actual == dataclasses.replace(update, recorded_until=_END), actual
    assert anchor(repo, CHILD) == update.base, (
        "the primary write published the new boundary"
    )


@pytest.mark.parametrize("failure", ["clock", "metadata"])
def test_optional_completion_failure_preserves_successful_primary(
    tmp_path: Path,
    failure: str,
) -> None:
    """Optional observation failure never rolls back the successful primary commit."""
    repo, old, update = _new_case(tmp_path)
    writer = stack_writes.GitStackRecordWriter(repo)
    observed: list[stack_records.RecordResult] = []
    with _metadata_failure(failure):
        warning = writer.refresh(
            update,
            old.base,
            expected_record=old,
            completion_clock=_completion_clock(repo, failure, observed=observed),
        )
    assert observed == [update], (
        "even a failed annotation observes the complete new primary"
    )
    assert warning is stack_record_ports.RefreshWarning.COMPLETION_UNCONFIRMED, (
        "the typed warning reports committed but unconfirmed metadata"
    )
    assert make_writer(repo).read(CHILD) == update, (
        "the committed start-only record survives"
    )
    assert anchor(repo, CHILD) == update.base, (
        "the successful anchor is never rolled back"
    )


@pytest.mark.parametrize("before_commit", [False, True])
def test_interrupt_preserves_the_publication_commit_point(
    tmp_path: Path,
    *,
    before_commit: bool,
    recording_recorder: RecordingRecorder,
) -> None:
    """Cancellation rolls back only if primary evidence has not been published."""
    repo, old, update = _new_case(tmp_path)
    writer = stack_writes.GitStackRecordWriter(repo)
    with (
        _metadata_failure("interrupt", before_commit=before_commit),
        pytest.raises(KeyboardInterrupt),
    ):
        writer.refresh(
            update,
            old.base,
            expected_record=old,
            completion_clock=_completion_clock(repo, "none"),
        )
    expected = old if before_commit else update
    assert make_writer(repo).read(CHILD) == expected, (
        "cancellation honours the point of no return"
    )
    assert anchor(repo, CHILD) == expected.base, "the record and anchor agree"
    if before_commit:
        assert recording_recorder.outcomes("stack_record_recovery") == ["rejected"], (
            "known incomplete publication is distinguished from unknown recovery"
        )


def test_rollback_keeps_partial_restoration_visibly_malformed(tmp_path: Path) -> None:
    """Restoring a boundary cannot publish the failed refresh's evidence with it."""
    repo, old, update = _new_case(tmp_path)
    observed: list[stack_records.RecordResult] = []
    original = stack_writes.GitStackRecordWriter._unset_configuration

    def read_before_tip_restore(
        store: stack_writes.GitStackRecordWriter, key: str
    ) -> None:
        """Read after restoring the boundary and before restoring the child tip."""
        if key.endswith(stack_record_git.RecordKey.RECORDED_FROM.value):
            observed.append(make_writer(repo).read(CHILD))
        original(store, key)

    writer = stack_writes.GitStackRecordWriter(repo)
    with (
        mock.patch.object(
            stack_writes.GitStackRecordWriter,
            "_unset_configuration",
            read_before_tip_restore,
        ),
        _metadata_failure("metadata", before_commit=True),
        pytest.raises(stack_record_ports.StackRecordError),
    ):
        writer.refresh(
            update,
            old.base,
            expected_record=old,
            completion_clock=_completion_clock(repo, "clock"),
        )
    assert observed, "the regression read between restoration of boundary and tip"
    assert isinstance(observed[0], stack_records.RecordMalformed), observed[0]
    assert make_writer(repo).read(CHILD) == old, (
        "the final evidence publishes the restored record"
    )


def test_primary_publication_discards_a_callers_completed_bound(tmp_path: Path) -> None:
    """A caller cannot make an unobserved completion authoritative in the primary."""
    repo, old, update = _new_case(tmp_path)
    supplied = dataclasses.replace(update, recorded_until=_END + dt.timedelta(days=1))
    writer = stack_writes.GitStackRecordWriter(repo)
    writer.refresh(
        supplied,
        old.base,
        expected_record=old,
        completion_clock=_completion_clock(repo, "clock"),
    )
    assert make_writer(repo).read(CHILD) == update, (
        "only the adapter can annotate observed completion"
    )


def test_refresh_requires_an_explicit_completion_clock(tmp_path: Path) -> None:
    """Omitting the dependency cannot silently acquire a host timestamp."""
    repo, old, update = _new_case(tmp_path)
    refresh = typ.cast(
        "cabc.Callable[..., object]", stack_writes.GitStackRecordWriter(repo).refresh
    )
    with pytest.raises(TypeError, match="completion_clock"):
        refresh(update, old.base, expected_record=old)
    assert make_writer(repo).read(CHILD) == old, "a missing dependency writes nothing"
