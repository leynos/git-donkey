"""Expose best-effort stack-record restoration outcomes without losing failure.

Direct configuration tests distinguish successful restoration from an unset or
add refusal. Real Git refresh tests inject each repair refusal after a primary
failure, preserving its exception identity while reporting incomplete repair
through typed error state, a static diagnostic and bounded observations.
"""

from __future__ import annotations

import contextlib
import dataclasses
import typing as typ
from unittest import mock

import pytest
from git import Git, GitCommandError

from git_donkey import (
    stack_record_evidence,
    stack_record_git,
    stack_record_ports,
    stack_record_refresh,
    stack_record_refresh_messages,
    stack_records,
    stack_store,
    stack_writes,
)
from tests.git_repo_helpers import config_section
from tests.unit.stack_store_helpers import CHILD, anchor
from tests.unit.test_stack_refresh_intervals import _END, _new_case

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from git import Repo

    from tests.observability_helpers import RecordingRecorder


@pytest.mark.parametrize("step", ["none", "unset", "add", "add_store"])
def test_configuration_restoration_reports_its_outcome(step: str) -> None:
    """Every refused configuration operation contributes to the result."""

    def unset(_key: str) -> None:
        """Refuse the selected restoration step."""
        if step == "unset":
            message = "private unset refusal"
            raise stack_record_ports.StackRecordError(message)

    def add(_key: str, _value: str) -> None:
        """Refuse the selected restoration step."""
        if step == "add_store":
            message = "private adapter add refusal"
            raise stack_record_ports.StackRecordError(message)
        if step == "add":
            command = "git config"
            raise GitCommandError(command, 128)

    restored = stack_record_refresh.restore_configuration(
        {stack_record_git.RecordKey.PARENT.value: "v1:branch:parent"},
        unset=unset,
        add=add,
        can_publish=True,
    )
    assert restored is (step == "none"), "all restoration failures are explicit"


@dataclasses.dataclass(slots=True)
class _RefusedRepair:
    """Recognize a repair operation without replacing production Git writes."""

    step: str
    old_base: str
    new_base: str
    markers: int = 0

    def refuses(self, method: str, args: tuple[object, ...]) -> bool:
        """Select only the configured rollback step."""
        if method == "config":
            return self._config_refusal(args)
        return (
            self.step == "anchor"
            and method == "update_ref"
            and args[1:] == (self.old_base, self.new_base)
        )

    def _config_refusal(self, args: tuple[object, ...]) -> bool:
        """Count markers and identify configuration restoration operations."""
        marker = stack_record_evidence.REFRESH_IN_PROGRESS in args
        if marker:
            self.markers += 1
        refused = {
            "invalidate": marker and self.markers > 1,
            "unset": "--unset-all" in args,
            "add": "--add" in args,
        }
        return refused.get(self.step, False)


@contextlib.contextmanager
def _failed_primary(
    fault: _RefusedRepair,
    failure: stack_record_ports.StackRecordError | KeyboardInterrupt,
) -> cabc.Generator[None]:
    """Apply real Git writes until the primary evidence or repair is refused."""
    original_call = Git._call_process
    original_write = stack_writes.GitStackRecordWriter._write_configuration

    def invoke(client: Git, method: str, *args: object, **kwargs: object) -> object:
        """Refuse one repair operation, otherwise use the real Git command."""
        if fault.refuses(method, args):
            command = "git repair"
            diagnostic = "private repair diagnostic"
            raise GitCommandError(command, 128, stderr=diagnostic)
        return original_call(client, method, *args, **kwargs)

    def write(
        writer: stack_writes.GitStackRecordWriter,
        record: stack_records.StackRecord,
        values: cabc.Mapping[stack_record_git.RecordKey, str],
    ) -> None:
        """Fail primary evidence only after preceding fields have changed."""
        if stack_record_git.RecordKey.EVIDENCE in values:
            raise failure
        original_write(writer, record, values)

    with (
        mock.patch.object(Git, "_call_process", invoke),
        mock.patch.object(
            stack_writes.GitStackRecordWriter, "_write_configuration", write
        ),
    ):
        yield


@pytest.mark.parametrize("step", ["none", "anchor", "invalidate", "unset", "add"])
@pytest.mark.parametrize("interrupt", [False, True])
def test_failed_refresh_exposes_each_rollback_outcome(
    tmp_path: Path,
    recording_recorder: RecordingRecorder,
    step: str,
    *,
    interrupt: bool,
) -> None:
    """A refused repair remains visible without replacing the primary failure."""
    repo, old, update = _new_case(tmp_path)
    fault = _RefusedRepair(step, old.base, update.base)
    message = "primary write refused"
    failure = (
        KeyboardInterrupt(message)
        if interrupt
        else stack_record_ports.StackRecordError(message)
    )
    original_cause = ValueError("private original cause")
    failure.__cause__ = original_cause

    with _failed_primary(fault, failure), pytest.raises(type(failure)) as caught:
        stack_writes.GitStackRecordWriter(repo).refresh(
            update, old.base, expected_record=old, completion_clock=lambda: _END
        )
    _assert_restored_state(repo, old, update, step)
    assert caught.value is failure, "the primary failure retains its identity"
    assert caught.value.args == (message,), "the original error arguments survive"
    assert caught.value.__cause__ is original_cause, "the original cause survives"
    complete = step == "none"
    if isinstance(failure, stack_record_ports.StackRecordError):
        assert failure.restoration_complete is complete, (
            "typed restoration state reaches the caller"
        )
        assert str(failure) == message, "the domain diagnostic remains unchanged"
        assert (
            "Rollback incomplete" in stack_record_refresh_messages.error_text(failure)
        ) is (not complete), "only the adapter adds incomplete-repair guidance"
    if not complete:
        assert any(
            "rollback incomplete" in note.lower() for note in failure.__notes__
        ), "incomplete repair has a static operator diagnostic"
    expected = "success" if complete else "failure"
    assert recording_recorder.outcomes("stack_record_restore") == [expected], (
        "the bounded recorder distinguishes full and partial restoration"
    )
    expected_kinds = [] if complete else ["stack_record_rollback_incomplete"]
    assert recording_recorder.error_kinds("stack_record_restore") == expected_kinds, (
        "partial repair has one fixed error class"
    )
    assert not recording_recorder.unbounded_values(), "all repair labels are bounded"
    assert not recording_recorder.leaked_details((CHILD, "private", update.base)), (
        "repair diagnostics never disclose private details"
    )


def _assert_restored_state(
    repo: Repo,
    old: stack_records.StackRecord,
    update: stack_records.StackRecord,
    step: str,
) -> None:
    """Verify each reported repair result against the actual stored Git state."""
    expected_anchor = update.base if step == "anchor" else old.base
    assert anchor(repo, CHILD) == expected_anchor, (
        "only a refused anchor repair leaves the new ref"
    )
    actual = stack_store.GitStackRecordReader(repo).read(CHILD)
    if step == "none":
        assert actual == old, "a completed repair restores the complete previous record"
    else:
        assert isinstance(actual, stack_records.RecordMalformed), (
            "every partial repair leaves the record visibly unusable"
        )
        assert (
            config_section(repo, CHILD)[stack_record_git.RecordKey.EVIDENCE.value]
            == stack_record_evidence.REFRESH_IN_PROGRESS
        ), "failed restoration never republishes authoritative evidence"
