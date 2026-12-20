"""Report incomplete refresh rollback through the real command error path.

A real Git configuration lock is installed after primary identity fields change.
The failed primary write and blocked repair must preserve their on-disk safety
contract while telling the command caller and bounded recorder that restoration
was incomplete. Reuse the publication suite's actual repository and lock setup.
"""

from __future__ import annotations

import datetime as dt
import typing as typ
from pathlib import Path

from git_donkey import stack_records, stack_store
from tests.integration.test_wheresat_refresh_publication import (
    _locked_primary_evidence,
    _prepare_journey,
    _record_with_clock,
)
from tests.integration.wheresat_helpers import Status

if typ.TYPE_CHECKING:
    import pytest

    from tests.observability_helpers import RecordingRecorder


def test_failed_refresh_reports_primary_refusal_and_incomplete_restoration(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    recording_recorder: RecordingRecorder,
) -> None:
    """The error envelope retains the primary failure and adds repair guidance."""
    journey, prior = _prepare_journey(tmp_path)
    observed: list[stack_records.RecordResult] = []
    with journey.scenario.repo() as repo:
        lock = Path(repo.git_dir) / "config.lock"
    try:
        with _locked_primary_evidence(lock, observed):
            result = _record_with_clock(
                journey,
                prior,
                capsys,
                lambda: dt.datetime(2026, 9, 1, 10, tzinfo=dt.UTC),
            )
    finally:
        lock.unlink(missing_ok=True)
    with journey.scenario.repo() as repo:
        reader = stack_store.GitStackRecordReader(repo)
        assert reader.anchor(prior.branch) == prior.base, (
            "the anchor repair completes before configuration repair"
        )
        assert isinstance(reader.read(prior.branch), stack_records.RecordMalformed), (
            "the partial record remains unusable after the blocked repair"
        )
    assert observed, (
        "the test actually blocked publication after identity fields changed"
    )
    assert result.exit_code == Status.UNUSABLE, result.envelope
    error = str(result.envelope["error"])
    assert "cannot write stackbaseevidence" in error, "retain the primary Git refusal"
    assert error.endswith(
        "Rollback incomplete. Inspect the stack record before retrying."
    ), error
    assert recording_recorder.outcomes("stack_record_restore") == ["failure"], (
        "failed restoration is a bounded operation outcome"
    )
    assert "stack_record_rollback_incomplete" in recording_recorder.error_kinds(
        "stack_record_write"
    ), "the command classifies its incomplete repair"
    assert not recording_recorder.unbounded_values(), "all labels are bounded"
    assert not recording_recorder.leaked_details((
        str(lock),
        prior.branch,
        prior.base,
    )), "the recorder receives no private record or lock identifiers"
