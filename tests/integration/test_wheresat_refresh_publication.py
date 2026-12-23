"""Reject partially published refresh records during command assessment.

Pause the production writer after its boundary update while another reader
runs the command. A new boundary must never borrow the previous refresh's
completed interval. This tests the lock-free reader contract beside the
interval, lock-admission and rollback suites.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import typing as typ
from pathlib import Path
from unittest import mock

import pytest

from git_donkey import (
    stack_record_git,
    stack_record_lock,
    stack_record_ports,
    stack_records,
    stack_store,
    stack_writes,
    utc_clock,
    wheresat,
)
from tests.integration.wheresat_helpers import Status, WheresatRun, in_directory
from tests.integration.wheresat_record_helpers import stored_record
from tests.integration.wheresat_scenarios import PULL_REQUEST, squashed
from tests.unit.test_stack_refresh_acknowledgement import _AppliedFailure

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git import Repo

    from tests.integration.wheresat_scenarios import Journey
    from tests.observability_helpers import RecordingRecorder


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
        ).refresh(
            first,
            original_record.base,
            expected_record=original_record,
            completion_clock=lambda: dt.datetime(2026, 9, 1, 9, 1, tzinfo=dt.UTC),
        )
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
        )
        with mock.patch.object(
            stack_writes.GitStackRecordWriter,
            "_write_configuration",
            pause_after_boundary,
        ):
            writer.refresh(
                update,
                prior.base,
                expected_record=prior,
                completion_clock=lambda: dt.datetime(2026, 9, 1, 9, 31, tzinfo=dt.UTC),
            )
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


@contextlib.contextmanager
def _locked_primary_evidence(
    lock: Path,
    observed: list[stack_records.RecordResult],
) -> cabc.Generator[None]:
    """Block the successful primary publication after all identity fields exist."""
    original = stack_writes.GitStackRecordWriter._write_configuration

    def write(
        writer: stack_writes.GitStackRecordWriter,
        record: stack_records.StackRecord,
        values: cabc.Mapping[stack_record_git.RecordKey, str],
    ) -> None:
        """Lock Git configuration immediately before primary evidence publication."""
        if tuple(values) == (stack_record_git.RecordKey.EVIDENCE,):
            observed.append(
                stack_store.GitStackRecordReader(writer.repo).read(record.branch)
            )
            lock.write_text("primary publication blocked", encoding="utf-8")
        original(writer, record, values)

    with mock.patch.object(
        stack_writes.GitStackRecordWriter, "_write_configuration", write
    ):
        yield


def test_failed_same_boundary_refresh_never_publishes_primary_evidence(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A blocked primary write and rollback leave no new authoritative record."""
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

        writer = stack_writes.GitStackRecordWriter(
            repo,
        )
        try:
            with (
                _locked_primary_evidence(lock, observed),
                pytest.raises(stack_record_ports.StackRecordError),
            ):
                writer.refresh(
                    update,
                    prior.base,
                    expected_record=prior,
                    completion_clock=lambda: dt.datetime(
                        2026, 9, 1, 10, 1, tzinfo=dt.UTC
                    ),
                )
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


def test_annotation_lock_failure_keeps_successful_start_only_record(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An optional annotation cannot invalidate an already committed primary."""
    journey, prior = _prepare_journey(tmp_path)
    with journey.scenario.repo() as repo:
        lock = Path(repo.git_dir) / "config.lock"
        update = dataclasses.replace(
            prior,
            recorded_from=journey.scenario.tip,
            recorded_at=dt.datetime(2026, 9, 1, 10, tzinfo=dt.UTC),
            recorded_until=None,
        )

        def fail_annotation() -> dt.datetime:
            """Make configuration unwritable after observing primary success."""
            assert stored_record(journey.scenario) == update, (
                "the primary commit precedes annotation"
            )
            lock.write_text("annotation blocked", encoding="utf-8")
            return dt.datetime(2026, 9, 1, 10, 1, tzinfo=dt.UTC)

        writer = stack_writes.GitStackRecordWriter(repo)
        try:
            writer.refresh(
                update,
                prior.base,
                expected_record=prior,
                completion_clock=fail_annotation,
            )
        finally:
            lock.unlink(missing_ok=True)
    assert stored_record(journey.scenario) == update, (
        "the successful start-only record remains readable"
    )
    result = journey.run(
        wheresat.WheresatOptions(parent=PULL_REQUEST, json=True), capsys
    )
    assert result.exit_code == Status.ESTABLISHED, result.envelope


def _record_with_clock(
    journey: Journey,
    prior: stack_records.StackRecord,
    capsys: pytest.CaptureFixture[str],
    clock: cabc.Callable[[], dt.datetime] | None = None,
) -> WheresatRun:
    """Record through the command composition root and capture its safe output."""
    capsys.readouterr()
    with in_directory(journey.directory):
        code = wheresat.run_git_wheresat(
            wheresat.WheresatOptions(
                parent=PULL_REQUEST, record=True, expected_old=prior.base, json=True
            ),
            dependencies=wheresat.WheresatDependencies(
                github=journey.forge, clock=clock
            ),
        )
    captured = capsys.readouterr()
    return WheresatRun(code, captured.out, captured.err)


def test_completion_warning_reaches_the_command_without_exception_details(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    recording_recorder: RecordingRecorder,
) -> None:
    """A committed record and safe warning survive a failing completion clock."""
    journey, prior = _prepare_journey(tmp_path)
    calls = 0

    def clock() -> dt.datetime:
        """Fail only the post-commit clock sample with a private diagnostic."""
        nonlocal calls
        calls += 1
        if calls > 1:
            diagnostic = "private-completion-clock-diagnostic"
            raise RuntimeError(diagnostic)
        return dt.datetime(2026, 9, 1, 10, tzinfo=dt.UTC)

    result = _record_with_clock(journey, prior, capsys, clock)
    warnings = typ.cast("list[str]", result.envelope["warnings"])
    assert result.exit_code == Status.ESTABLISHED, result.envelope
    assert warnings, "the completion outcome reaches the existing warnings path"
    assert "committed" in warnings[0], warnings
    assert "completion metadata" in warnings[0], warnings
    assert "private-completion-clock-diagnostic" not in result.stdout + result.stderr, (
        "clock exception details must not reach command output"
    )
    assert stored_record(journey.scenario).recorded_until is None, (
        "the primary remains committed without annotation"
    )
    assert recording_recorder.outcomes("stack_record_write")[-1] == "unavailable", (
        "degraded publication is distinct from plain success"
    )
    assert "stack_record_completion_unavailable" in recording_recorder.error_kinds(
        "stack_record_write"
    ), "the missing annotation has a bounded diagnostic"
    assert not recording_recorder.unbounded_values(), "all labels are bounded"
    assert "evidence_collection" in recording_recorder.span_operations(), (
        "collection timing includes the optional ordering query"
    )


def test_default_clock_is_bound_at_command_composition(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Composition supplies the named default to both observation reads."""
    journey, prior = _prepare_journey(tmp_path)
    observed = dt.datetime(2026, 9, 1, 10, tzinfo=dt.UTC)
    monkeypatch.setattr(utc_clock, "utc_now", lambda: observed)
    result = _record_with_clock(journey, prior, capsys)
    assert result.exit_code == Status.ESTABLISHED, result.envelope
    stored = stored_record(journey.scenario)
    assert stored.recorded_at == observed, (
        "the composition root supplied the start port"
    )
    assert stored.recorded_until == observed, "the same named port supplies completion"


def test_command_samples_the_start_before_lock_admission(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Time spent waiting for the record lock falls inside the interval.

    A start sampled after admission would place a squash that landed during
    the wait before the refresh, and Gate 8 would wrongly keep the record.
    """
    journey, prior = _prepare_journey(tmp_path)
    before = dt.datetime(2026, 9, 1, 10, tzinfo=dt.UTC)
    after = dt.datetime(2026, 9, 1, 10, 5, tzinfo=dt.UTC)
    admissions: list[Repo] = []
    original_lock = stack_record_lock.record_lock

    @contextlib.contextmanager
    def observed_lock(repo: Repo) -> cabc.Generator[None]:
        """Advance the clock once the real lock has admitted the writer."""
        with original_lock(repo):
            admissions.append(repo)
            yield

    monkeypatch.setattr(stack_record_lock, "record_lock", observed_lock)
    result = _record_with_clock(
        journey, prior, capsys, lambda: after if admissions else before
    )
    assert result.exit_code == Status.ESTABLISHED, result.envelope
    assert admissions, "the refresh took the record lock"
    stored = stored_record(journey.scenario)
    assert stored.recorded_at == before, "the start precedes lock admission"
    assert stored.recorded_until == after, "completion follows lock admission"


@pytest.mark.parametrize("verified", [False, True])
def test_command_distinguishes_confirmed_and_unknown_primary_publication(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    verified: bool,
    recording_recorder: RecordingRecorder,
) -> None:
    """Command output distinguishes committed writes from uncertain publication."""
    journey, prior = _prepare_journey(tmp_path)
    with _AppliedFailure("error", not verified).install():
        result = _record_with_clock(
            journey,
            prior,
            capsys,
            lambda: dt.datetime(2026, 9, 1, 10, tzinfo=dt.UTC),
        )
    if verified:
        assert result.exit_code == Status.ESTABLISHED, result.envelope
        warnings = typ.cast("list[str]", result.envelope["warnings"])
        assert warnings, "confirmed publication supplies a safe warning"
        assert "confirmed committed" in warnings[0], warnings
    else:
        assert result.exit_code == Status.UNUSABLE, result.envelope
        assert "could not be verified" in str(result.envelope["error"]), result.envelope
    assert "private probe diagnostic" not in result.stdout + result.stderr, (
        "probe exceptions stay private"
    )
    assert stored_record(journey.scenario).recorded_until is None, (
        "no committed record was rolled back"
    )

    if not verified:
        assert "stack_record_publication_unverified" in recording_recorder.error_kinds(
            "stack_record_write"
        ), "unknown publication has a bounded diagnostic"
    assert not recording_recorder.unbounded_values(), "publication labels are bounded"


def test_lost_annotation_acknowledgement_preserves_stored_completion(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unconfirmed annotation can already be durable when Git reports failure."""
    journey, prior = _prepare_journey(tmp_path)
    write = stack_writes.GitStackRecordWriter._write_configuration
    observed = dt.datetime(2026, 9, 1, 10, tzinfo=dt.UTC)

    def apply_then_fail(
        writer: stack_writes.GitStackRecordWriter,
        record: stack_records.StackRecord,
        values: cabc.Mapping[stack_record_git.RecordKey, str],
    ) -> None:
        """Lose the acknowledgement only after the actual metadata write."""
        write(writer, record, values)
        if record.recorded_until is not None:
            message = "private annotation diagnostic"
            raise stack_record_ports.StackRecordError(message)

    with mock.patch.object(
        stack_writes.GitStackRecordWriter, "_write_configuration", apply_then_fail
    ):
        result = _record_with_clock(journey, prior, capsys, lambda: observed)
    assert result.exit_code == Status.ESTABLISHED, result.envelope
    assert stored_record(journey.scenario).recorded_until == observed, (
        "a lost acknowledgement must not undo the annotation"
    )
    warnings = typ.cast("list[str]", result.envelope["warnings"])
    assert any("could not be confirmed" in warning for warning in warnings), warnings
    assert "private annotation diagnostic" not in result.stdout + result.stderr, (
        "the warning must not expose the adapter failure"
    )
