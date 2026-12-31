"""Verify bounded storage observations at the scratch command boundary.

An isolated process table and recording recorder expose command and lock
spans without a live checkout, production logging or external services.
"""

import datetime as dt
import logging
import os
import typing as typ
from pathlib import Path

import pytest

from git_donkey import observability, scratch, scratch_observability, scratch_runtime
from git_donkey.scratch_recognition import Process
from tests.observability_helpers import RecordingRecorder, declared_attribute_values
from tests.scratch_process_table import MANAGER, DeniedTable, add_process


def test_scratch_storage_spans(tmp_path: Path) -> None:
    """Storage and lock timings must never include user-provided identifiers."""
    recording_recorder = RecordingRecorder()
    proc = tmp_path / "proc"
    (proc / "self/fd").mkdir(parents=True)
    (proc / "self/mountinfo").touch()
    inputs = scratch.Inputs(
        dt.datetime(2026, 1, 1, tzinfo=dt.UTC), proc, "operator", os.getuid()
    )
    payload = tmp_path / "payload"
    payload.touch()
    args_list = [
        ["create", "active", "private-name", "--purpose", "secret"],
        ["update", "active", "private-name", "--to", "evidence"],
        ["migrate", "active", "private-import", str(payload), "--purpose", "secret"],
    ]
    for args in args_list:
        scratch.main(
            args,
            inputs=inputs,
            recorder=recording_recorder,
            locate=lambda: tmp_path / "repo",
        )
    operations = {span.operation for span in recording_recorder.spans}
    assert {
        "scratch_create",
        "scratch_migrate",
        "scratch_update",
        "scratch_lock_wait",
    } <= operations, "Time each transaction and lock"
    assert operations | {"scratch_review"} <= set(
        typ.get_args(observability.Operation.__value__)
    ), "Declare every operation"
    assert recording_recorder.outcomes("scratch_lock_wait") == ["success"] * len(
        args_list
    ), "Record acquired locks"
    for record in recording_recorder.observations:
        assert set(record.attributes().values()) <= declared_attribute_values(), (
            "Use only bounded labels"
        )


def test_lock_failure(tmp_path: Path, recording_recorder: RecordingRecorder) -> None:
    """A refused lock reports a bounded failure without emitting the exception text."""

    def refuse(_fd: int) -> typ.Never:
        """Refuse the injected acquisition without touching other locks."""
        raise PermissionError(str(tmp_path))

    with (
        pytest.raises(PermissionError),
        scratch_runtime.locked(
            tmp_path,
            acquire=lambda fd: scratch_observability._acquire(
                fd, recorder=recording_recorder, acquire=refuse
            ),
        ),
    ):
        pytest.fail("A failed lock must never admit a writer")
    assert recording_recorder.outcomes("scratch_lock_wait") == ["failure"], (
        "Report failure"
    )
    assert recording_recorder.error_kinds("scratch_lock_wait") == ["os_error"], (
        "Classify the failure"
    )
    assert str(tmp_path) not in repr(recording_recorder.observations), (
        "Omit local details"
    )


def test_the_runtime_times_a_question_only_when_it_asks_one(
    tmp_path: Path, recording_recorder: RecordingRecorder
) -> None:
    """Without a denied probe, systemd is not asked and no question is timed."""
    proc = tmp_path / "proc"
    (proc / "self/fd").mkdir(parents=True)
    (proc / "self/mountinfo").touch()
    inputs = scratch.Inputs(
        dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
        DeniedTable(proc),
        "operator",
        os.getuid(),
        lambda _: MANAGER,
    )
    runtime = scratch._runtime(inputs, recording_recorder)

    runtime.inspect(tmp_path)
    assert recording_recorder.span_operations() == ["scratch_inspect"], "no gap"

    facts = Process("systemd", parent=1, session=100, started=500)
    add_process(proc, 100, facts)
    runtime.inspect(tmp_path)
    assert recording_recorder.span_operations() == [
        "scratch_inspect",
        "scratch_user_manager",
        "scratch_inspect",
    ], "one question, inside the inspection that met the gap"


def test_one_record_follows_the_question_and_precedes_the_inspection_s(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Each question gives one record, between the two span records."""
    proc = tmp_path / "proc"
    (proc / "self/fd").mkdir(parents=True)
    (proc / "self/mountinfo").touch()
    add_process(proc, 100, Process("systemd", parent=1, session=100, started=500))
    inputs = scratch.Inputs(
        dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
        DeniedTable(proc),
        "operator",
        os.getuid(),
        lambda _: MANAGER,
    )
    caplog.set_level(logging.INFO)
    recorder = observability.LoggingRecorder(logging.getLogger("scratch"))
    runtime = scratch._runtime(inputs, recorder)

    runtime.inspect(tmp_path)

    lines = [
        (record.getMessage(), record.__dict__.get("operation"))
        for record in caplog.records
    ]
    assert lines == [
        ("git-donkey workflow duration", "scratch_user_manager"),
        ("Scratch user manager", "scratch_user_manager"),
        ("git-donkey workflow duration", "scratch_inspect"),
    ], caplog.text
