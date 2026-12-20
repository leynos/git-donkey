"""Reject partially published refresh records during command assessment.

Pause the production writer after its boundary update while another reader
runs the command. A new boundary must never borrow the previous refresh's
completed interval. This tests the lock-free reader contract beside the
interval, lock-admission and rollback suites.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import typing as typ
from unittest import mock

from git_donkey import (
    stack_record_git,
    stack_records,
    stack_store,
    stack_writes,
    wheresat,
)
from tests.integration.wheresat_helpers import Status
from tests.integration.wheresat_record_helpers import stored_record
from tests.integration.wheresat_scenarios import PULL_REQUEST, squashed

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    import pytest

    from tests.integration.wheresat_scenarios import Journey


def _prepare_journey(tmp_path: Path) -> tuple[Journey, stack_records.StackRecord]:
    """Store a completed interval that belongs to the initial recorded boundary."""
    journey = squashed(tmp_path)
    original_record = stored_record(journey.scenario)
    with journey.scenario.repo() as repo:
        target = repo.commit(journey.landed).parents[0].hexsha
        first = dataclasses.replace(
            original_record,
            evidence=stack_records.EVIDENCE_REFRESHED,
            recorded_target=target,
            recorded_at=dt.datetime(2026, 9, 1, 9, tzinfo=dt.UTC),
        )
        stack_writes.GitStackRecordWriter(
            repo,
            refresh_clock=lambda: dt.datetime(2026, 9, 1, 9, 1, tzinfo=dt.UTC),
        ).refresh(first, original_record.base, expected_record=original_record)
    return journey, stored_record(journey.scenario)


def test_read_after_boundary_write_never_reuses_previous_interval(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A concurrent command cannot assess a new base with old completion metadata."""
    journey, prior = _prepare_journey(tmp_path)
    reads: list[stack_records.RecordResult] = []
    assessments = []
    original_write = stack_writes.GitStackRecordWriter._write_configuration

    def pause_after_boundary(
        writer: stack_writes.GitStackRecordWriter,
        record: stack_records.StackRecord,
        values: cabc.Mapping[stack_record_git.RecordKey, str],
    ) -> None:
        """Read and assess between the boundary and final evidence publications."""
        for key, value in values.items():
            original_write(writer, record, {key: value})
            if key is stack_record_git.RecordKey.BASE and not reads:
                reads.append(
                    stack_store.GitStackRecordReader(writer.repo).read(record.branch)
                )
                assessments.append(
                    journey.run(
                        wheresat.WheresatOptions(
                            parent=PULL_REQUEST, no_fetch=True, json=True
                        ),
                        capsys,
                    )
                )

    with journey.scenario.repo() as repo:
        boundary = repo.commit(journey.scenario.tip).parents[0].hexsha
        update = dataclasses.replace(
            prior,
            base=boundary,
            recorded_from=journey.scenario.tip,
            recorded_at=dt.datetime(2026, 9, 1, 9, 29, tzinfo=dt.UTC),
            recorded_until=None,
        )
        writer = stack_writes.GitStackRecordWriter(
            repo,
            refresh_clock=lambda: dt.datetime(2026, 9, 1, 9, 31, tzinfo=dt.UTC),
        )
        with mock.patch.object(
            stack_writes.GitStackRecordWriter,
            "_write_configuration",
            pause_after_boundary,
        ):
            writer.refresh(update, prior.base, expected_record=prior)
    assert reads, "the regression read between boundary and evidence updates"
    assert isinstance(reads[0], stack_records.RecordMalformed), (
        "an in-flight record cannot attach the previous interval to a new boundary"
    )
    assert assessments[0].exit_code == Status.INDETERMINATE, assessments[0].envelope
    final = stored_record(journey.scenario)
    assert final.base == boundary, "the completed record publishes the new boundary"
    assert final.recorded_at == update.recorded_at, (
        "the new interval belongs to the new base"
    )
