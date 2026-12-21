"""Preserve failed record observations across the refresh command.

These real-repository cases check the read failures before assessment and
before mutation. An unavailable observation must stay indeterminate without a
retry, while a failed anchor or rollback capture must produce a usage error.
Both paths retain their complete diagnostics and leave every recorded artefact
unchanged.

The successful writes, concurrent configuration changes and writer construction
checks remain in test_wheresat_record_writes.py. The adapter's error translation
is covered in tests/unit/test_stack_store_reads.py. These command tests use the
same repository builders and state fingerprints as the other refresh suites.
"""

from __future__ import annotations

import typing as typ
from unittest import mock

import pytest
from git import Git, GitCommandError

from git_donkey import (
    stack_record_git,
    stack_record_ports,
    stack_record_publication,
    stack_record_refresh,
    stack_records,
    stack_store,
    wheresat,
)
from tests.integration.wheresat_helpers import (
    Status,
    reading,
    run_wheresat_in,
    stacked_child,
)
from tests.output_assertions import require_line

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

pytestmark = [
    pytest.mark.timeout(120),
    pytest.mark.usefixtures("_fixed_commit_dates"),
]


@pytest.mark.parametrize("git_error", [False, True])
@pytest.mark.parametrize("json_output", [False, True])
def test_observation_read_failure_prevents_refresh(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    git_error: bool,
    json_output: bool,
) -> None:
    """An unreadable observation remains unavailable even if a retry would work."""
    scenario = stacked_child(tmp_path)
    before = reading(scenario)
    original = stack_store.GitStackRecordReader.read
    reads = 0

    def fail_first(
        reader: stack_store.GitStackRecordReader, branch: str
    ) -> stack_records.RecordResult:
        """Fail the observation and allow subsequent reads to expose a retry."""
        nonlocal reads
        reads += 1
        if reads == 1:
            message = "initial record observation unavailable"
            if git_error:
                error = GitCommandError(["git", "config"], 128, stderr=message)
                with mock.patch.object(Git, "config", side_effect=error, create=True):
                    return original(reader, branch)
            raise stack_record_ports.StackRecordError(message)
        return original(reader, branch)

    with mock.patch.object(stack_store.GitStackRecordReader, "read", fail_first):
        run = run_wheresat_in(
            scenario,
            wheresat.WheresatOptions(
                record=True, expected_old=scenario.boundary, json=json_output
            ),
            capsys,
        )

    assert run.exit_code == Status.INDETERMINATE, run
    diagnostic = (
        "cannot read the stack record for 'child': "
        "stderr: 'initial record observation unavailable'"
        if git_error
        else "initial record observation unavailable"
    )
    reason = (
        "the stack record for child is unusable: "
        f"the record could not be read: {diagnostic}"
    )
    if json_output:
        assert run.envelope["verdict"] == "indeterminate", run
        assert run.envelope["exitCode"] == Status.INDETERMINATE, run
        assert run.envelope["reasons"] == [reason], run
    else:
        require_line(run.stdout, f"  - {reason}")
    assert reads == 1, "the command must preserve the failed observation"
    assert not before.differences(reading(scenario)), (
        "a failed observation writes nothing"
    )


@pytest.mark.parametrize("phase", ["anchor", "rollback"])
def test_rollback_capture_read_failure_preserves_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], phase: str
) -> None:
    """Refuse before writing when validation passes but rollback capture fails."""
    scenario = stacked_child(tmp_path)
    before = reading(scenario)
    original = stack_record_refresh.publish_locked
    capture_attempted = False

    def fail_capture(
        publisher: stack_record_refresh.PrimaryPublication,
        recovery: stack_record_publication.RecordRecovery,
        record: stack_records.StackRecord,
        values: cabc.Mapping[stack_record_git.RecordKey, str],
    ) -> stack_record_publication.PublicationOutcome:
        """Fail Git's configuration listing after the lock-held comparison."""
        nonlocal capture_attempted
        capture_attempted = True
        error = GitCommandError(
            ["git", "config"], 128, stderr="rollback configuration unavailable"
        )
        with mock.patch.object(Git, "config", side_effect=error, create=True):
            return original(publisher, recovery, record, values)

    def fail_anchor(
        reader: stack_store.GitStackRecordReader, branch: str
    ) -> str | None:
        """Fail the refresh expectation read before constructing a writer."""
        nonlocal capture_attempted
        capture_attempted = True
        error = GitCommandError(
            ["git", "for-each-ref"], 128, stderr="rollback configuration unavailable"
        )
        with mock.patch.object(Git, "for_each_ref", side_effect=error, create=True):
            return original_anchor(reader, branch)

    original_anchor = stack_store.GitStackRecordReader.anchor
    target, name, replacement = (
        (stack_store.GitStackRecordReader, "anchor", fail_anchor)
        if phase == "anchor"
        else (stack_record_refresh, "publish_locked", fail_capture)
    )
    with mock.patch.object(target, name, replacement):
        run = run_wheresat_in(
            scenario,
            wheresat.WheresatOptions(
                record=True, json=True, expected_old=scenario.boundary
            ),
            capsys,
        )

    assert capture_attempted, "the validated refresh reached rollback-state capture"
    assert run.exit_code == Status.UNUSABLE, run
    expected = (
        "the anchor for 'child' cannot be read, so it cannot be refreshed: "
        "cannot read the anchor for 'child': "
        "stderr: 'rollback configuration unavailable'"
        if phase == "anchor"
        else "the record for 'child' could not be written: "
        "cannot capture the stack record for 'child': "
        "stderr: 'rollback configuration unavailable'"
    )
    assert run.envelope["error"] == expected, run
    assert not before.differences(reading(scenario)), "no artefact changed"
