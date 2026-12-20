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
from pathlib import Path
from unittest import mock

import pytest

from git_donkey import (
    stack_record_git,
    stack_record_ports,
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


def test_failed_same_boundary_refresh_never_publishes_primary_evidence(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An unwritable completion and rollback leave no authoritative new observation."""
    journey, prior = _prepare_journey(tmp_path)
    observed: list[stack_records.RecordResult] = []
    with journey.scenario.repo() as repo:
        lock = Path(repo.git_dir) / "config.lock"
        update = dataclasses.replace(
            prior,
            recorded_from=journey.scenario.tip,
            recorded_at=dt.datetime(2026, 9, 1, 10, tzinfo=dt.UTC),
            recorded_until=None,
        )

        def fail_publication() -> dt.datetime:
            """Block final publication after the primary fields are written."""
            observed.append(stack_store.GitStackRecordReader(repo).read(prior.branch))
            lock.write_text("completion blocked by regression", encoding="utf-8")
            return dt.datetime(2026, 9, 1, 10, 1, tzinfo=dt.UTC)

        writer = stack_writes.GitStackRecordWriter(repo, refresh_clock=fail_publication)
        try:
            with pytest.raises(stack_record_ports.StackRecordError):
                writer.refresh(update, prior.base, expected_record=prior)
        finally:
            lock.unlink(missing_ok=True)
        final = stack_store.GitStackRecordReader(repo).read(prior.branch)
    assert observed, "the regression observed fields before completion publication"
    assert isinstance(observed[0], stack_records.RecordMalformed), observed[0]
    assert isinstance(final, stack_records.RecordMalformed), final
    result = journey.run(
        wheresat.WheresatOptions(parent=PULL_REQUEST, no_fetch=True, json=True), capsys
    )
    assert result.exit_code == Status.INDETERMINATE, result.envelope


def _legacy_partial_update(
    journey: Journey,
    prior: stack_records.StackRecord,
    field: str,
) -> None:
    """Simulate a released writer that changes identity fields before evidence."""
    with journey.scenario.repo() as repo:
        value = journey.scenario.tip
        key = stack_record_git.RecordKey.RECORDED_FROM
        match field:
            case "base":
                value = repo.commit(journey.scenario.tip).parents[0].hexsha
                repo.git.update_ref(
                    stack_record_git.base_ref_path(prior.branch), value, prior.base
                )
                key = stack_record_git.RecordKey.BASE
            case "parent":
                value = stack_record_git.render_parent(
                    stack_records.StackParent("other", None)
                )
                key = stack_record_git.RecordKey.PARENT
        repo.git.config(
            "--local", "--replace-all", f"branch.{prior.branch}.{key.value}", value
        )


@pytest.mark.parametrize("field", ["base", "from", "parent"])
def test_legacy_field_order_cannot_reuse_bound_interval(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    field: str,
) -> None:
    """A lock-free new reader rejects identity changes under previous new evidence."""
    journey, prior = _prepare_journey(tmp_path)
    _legacy_partial_update(journey, prior, field)
    with journey.scenario.repo() as repo:
        mixed = stack_store.GitStackRecordReader(repo).read(prior.branch)
    result = journey.run(
        wheresat.WheresatOptions(parent=PULL_REQUEST, no_fetch=True, json=True), capsys
    )
    assert isinstance(mixed, stack_records.RecordMalformed), mixed
    assert result.exit_code == Status.INDETERMINATE, result.envelope
    with journey.scenario.repo() as repo:
        repo.git.config(
            "--local",
            "--replace-all",
            f"branch.{prior.branch}.stackbaseevidence",
            stack_records.EVIDENCE_REFRESHED,
        )
        legacy = stack_store.GitStackRecordReader(repo).read(prior.branch)
    assert isinstance(legacy, stack_records.StackRecord), legacy
    assert legacy.recorded_target is None, (
        "a completed legacy write supplies no interval"
    )
