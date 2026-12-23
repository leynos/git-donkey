"""Bound the successful primary publication before comparing later integrations.

Delay the evidence write while the fixture creates a real squash. The completion
clock must be sampled after that publication, so Gate 8 sees an overlapping
interval. This complements the lock-admission and partial-field reader suites.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import threading
import typing as typ

from git_donkey import stack_record_git, stack_records, stack_writes, wheresat_records
from tests.integration.test_wheresat_refresh_overlap import _record_gate_outcomes
from tests.integration.wheresat_record_helpers import stored_record
from tests.integration.wheresat_scenarios import squashed

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    import pytest

    from tests.integration.wheresat_helpers import WheresatScenario

_START = dt.datetime(2026, 9, 1, 9, 29, tzinfo=dt.UTC)
_END = dt.datetime(2026, 9, 1, 9, 31, tzinfo=dt.UTC)


@dataclasses.dataclass(slots=True)
class _DelayedPublication:
    """Pause the first evidence write until the squash has actually landed."""

    ready: threading.Event = dataclasses.field(default_factory=threading.Event)
    release: threading.Event = dataclasses.field(default_factory=threading.Event)
    errors: list[BaseException] = dataclasses.field(default_factory=list)
    thread: threading.Thread | None = None

    def enqueue(self, scenario: WheresatScenario) -> None:
        """Start a production refresh and wait for its primary evidence write."""
        old = stored_record(scenario)
        with scenario.repo() as repo:
            target = repo.commit("origin/HEAD").hexsha
        record = dataclasses.replace(
            old,
            recorded_from=scenario.worktree_head(),
            evidence=stack_records.EVIDENCE_REFRESHED,
            recorded_target=target,
            recorded_at=_START,
        )
        fixture = self

        class DelayedWriter(stack_writes.GitStackRecordWriter):
            """Delay final primary evidence while all previous fields are ready."""

            def _write_configuration(
                self,
                record: stack_records.StackRecord,
                values: cabc.Mapping[stack_record_git.RecordKey, str],
            ) -> None:
                """Pause only the first evidence publication."""
                if (
                    stack_record_git.RecordKey.EVIDENCE in values
                    and not fixture.ready.is_set()
                ):
                    fixture.ready.set()
                    assert fixture.release.wait(timeout=10), (
                        "the fixture releases publication after squash"
                    )
                super()._write_configuration(record, values)

        def refresh() -> None:
            """Capture any thread failure for the parent test to assert."""
            try:
                with scenario.repo() as repo:
                    writer = DelayedWriter(repo)
                    writer.refresh(
                        record,
                        old.base,
                        expected_record=old,
                        completion_clock=lambda: (
                            _END if self.release.is_set() else _START
                        ),
                    )
            except BaseException as exc:  # ruff: ignore[catch-exception-or-base-exception] - asserted by finish
                self.errors.append(exc)

        self.thread = threading.Thread(target=refresh)
        self.thread.start()
        assert self.ready.wait(timeout=10), (
            "the refresh reached evidence publication before squash"
        )

    def finish(self) -> None:
        """Publish the primary record after squash and require the writer to finish."""
        self.release.set()
        if self.thread is not None:
            self.thread.join(timeout=10)
            assert not self.thread.is_alive(), (
                "the writer completed after publication was released"
            )
        assert not self.errors, self.errors


def test_squash_before_delayed_primary_publication_is_not_later_integration(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The recorded completion bounds the successful evidence write itself."""
    waiting = _DelayedPublication()
    try:
        journey = squashed(tmp_path, before_merge=waiting.enqueue)
    finally:
        waiting.finish()
    outcomes = _record_gate_outcomes(journey, capsys)
    assert outcomes, "the command assessed the published record"
    assert all(
        one.outcome is wheresat_records.GateOutcome.INDETERMINATE
        and one.ordering_uncertainty == "overlapping"
        for one in outcomes
    ), "squash during delayed primary publication overlaps the refresh"
    assert stored_record(journey.scenario).recorded_until == _END, (
        "completion is sampled after the evidence becomes readable"
    )
