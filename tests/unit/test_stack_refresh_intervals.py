"""Bound record refresh writes with UTC observations around the primary update.

Use real Git repositories to verify completion metadata and rollback. Pair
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

_START = dt.datetime(2026, 9, 1, 9, 29, tzinfo=dt.UTC)
_END = dt.datetime(2026, 9, 1, 9, 31, tzinfo=dt.UTC)
_COMPLETION_WRITE = 2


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


def _completion_clock(repo: Repo, failure: str) -> cabc.Callable[[], dt.datetime]:
    """Observe the primary write before returning or failing its upper bound."""

    def complete() -> dt.datetime:
        """Require primary records to expose no optimistic completion."""
        partial = make_writer(repo).read(CHILD)
        assert isinstance(partial, stack_records.StackRecord), partial
        assert partial.recorded_until is None, (
            "primary records expose no optimistic completion"
        )
        if failure == "clock":
            message = "completion clock unavailable"
            raise RuntimeError(message)
        return _END

    return complete


@contextlib.contextmanager
def _metadata_failure(failure: str) -> cabc.Generator[None]:
    """Fail only the completion update and allow rollback writes to succeed."""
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
        if calls == _COMPLETION_WRITE:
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
    writer = stack_writes.GitStackRecordWriter(
        repo, refresh_clock=_completion_clock(repo, "none")
    )
    writer.refresh(update, old.base, expected_record=old)
    actual = make_writer(repo).read(CHILD)
    assert actual == dataclasses.replace(update, recorded_until=_END), actual
    assert anchor(repo, CHILD) == update.base, (
        "the primary write published the new boundary"
    )


@pytest.mark.parametrize("failure", ["clock", "metadata", "interrupt"])
def test_refresh_completion_failure_rolls_back_both_artefacts(
    tmp_path: Path, failure: str
) -> None:
    """Completion failures restore configuration and the previously captured anchor."""
    repo, old, update = _new_case(tmp_path)
    writer = stack_writes.GitStackRecordWriter(
        repo, refresh_clock=_completion_clock(repo, failure)
    )
    expected_error = (
        KeyboardInterrupt
        if failure == "interrupt"
        else stack_record_ports.StackRecordError
    )
    with _metadata_failure(failure), pytest.raises(expected_error):
        writer.refresh(update, old.base, expected_record=old)
    assert make_writer(repo).read(CHILD) == old, (
        "a completion failure restores the original record"
    )
    assert anchor(repo, CHILD) == old.base, "the primary anchor update is also restored"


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

    writer = stack_writes.GitStackRecordWriter(
        repo, refresh_clock=_completion_clock(repo, "clock")
    )
    with (
        mock.patch.object(
            stack_writes.GitStackRecordWriter,
            "_unset_configuration",
            read_before_tip_restore,
        ),
        pytest.raises(stack_record_ports.StackRecordError),
    ):
        writer.refresh(update, old.base, expected_record=old)
    assert observed, "the regression read between restoration of boundary and tip"
    assert isinstance(observed[0], stack_records.RecordMalformed), observed[0]
    assert make_writer(repo).read(CHILD) == old, (
        "the final evidence publishes the restored record"
    )
