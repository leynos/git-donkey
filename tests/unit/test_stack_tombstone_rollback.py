"""Recognize completed tombstone restoration after a failed create.

Use real refs to distinguish an unchanged tombstone, a missing one that can be
recreated, a replaced generation that must survive, and an actual ref-lock
refusal. The primary failure remains visible while restoration status matches
the stored state rather than whether an unnecessary write happened to succeed.
"""

from __future__ import annotations

import typing as typ
from unittest import mock

import pytest

from git_donkey import (
    stack_record_git,
    stack_record_ports,
    stack_records,
    stack_store,
    stack_writes,
)
from tests.git_repo_helpers import config_section
from tests.unit.stack_store_helpers import (
    CHILD,
    advance,
    anchor,
    make_record,
    make_repo,
    make_writer,
)
from tests.unit.test_stack_store_refusals import _lock_ref

if typ.TYPE_CHECKING:
    from pathlib import Path

    from tests.observability_helpers import RecordingRecorder


@pytest.mark.parametrize("mode", ["unchanged", "absent", "different", "locked"])
def test_failed_create_reports_the_actual_tombstone_restoration_state(
    tmp_path: Path,
    recording_recorder: RecordingRecorder,
    mode: str,
) -> None:
    """An unchanged old tip is complete, while a changed or locked ref is not."""
    repo = make_repo(tmp_path)
    tip = repo.head.commit.hexsha
    repo.git.branch(CHILD, tip)
    store = make_writer(repo)
    store.preserve_tip(CHILD, tip)
    other = advance(repo)
    ref = stack_record_git.tombstone_ref_path(CHILD)
    failure = stack_record_ports.StackRecordError("retirement failed")
    locks: list[Path] = []

    def retire(
        _writer: stack_writes.GitStackRecordWriter,
        _branch: str,
        _base: str,
        _old_tip: str,
    ) -> None:
        """Fail retirement after leaving the selected real primary-ref state."""
        match mode:
            case "absent" | "locked":
                repo.git.update_ref("-d", ref, tip)
                if mode == "locked":
                    locks.append(_lock_ref(repo, ref))
            case "different":
                repo.git.update_ref(ref, other, tip)
        raise failure

    try:
        with (
            mock.patch.object(
                stack_writes.GitStackRecordWriter, "_retire_tombstone", retire
            ),
            pytest.raises(stack_record_ports.StackRecordError) as caught,
        ):
            store.create(make_record(CHILD, other))
    finally:
        for lock in locks:
            lock.unlink()
    assert caught.value is failure, "rollback preserves the primary failure identity"
    assert failure.restoration_complete is (mode in {"unchanged", "absent"}), (
        "restoration reflects the state that remains after rollback"
    )
    assert (
        store.tombstone(CHILD)
        == {
            "unchanged": tip,
            "absent": tip,
            "different": other,
            "locked": None,
        }[mode]
    ), "rollback preserves or recreates only the expected generation"
    assert anchor(repo, CHILD) is None, "the failed create removes its anchor"
    assert not config_section(repo, CHILD), (
        "the failed create restores its empty configuration"
    )
    assert isinstance(
        stack_store.GitStackRecordReader(repo).read(CHILD), stack_records.RecordAbsent
    ), "the failed create leaves no live record"
    assert recording_recorder.outcomes("stack_record_restore") == [
        "success" if mode in {"unchanged", "absent"} else "failure"
    ], "the bounded outcome agrees with the actual repair state"
