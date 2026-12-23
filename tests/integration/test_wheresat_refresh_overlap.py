"""Keep a squash that lands during a delayed refresh chronologically pending.

Hold the shared record lock while creating the squash, then admit the waiting
production writer. Run the command against the persisted interval and scripted
forge metadata. This complements the ordinary before/after command sequences
in ``test_wheresat_refresh_order`` with the lock-admission race from issue #215.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import threading
import typing as typ
from unittest import mock

from git_donkey import (
    stack_record_lock,
    stack_records,
    stack_writes,
    wheresat,
    wheresat_gates,
    wheresat_policy,
    wheresat_records,
)
from tests.integration.wheresat_helpers import Status
from tests.integration.wheresat_record_helpers import stored_record
from tests.integration.wheresat_scenarios import PULL_REQUEST, squashed

if typ.TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from tests.integration.wheresat_helpers import WheresatScenario
    from tests.integration.wheresat_scenarios import Journey


_START = dt.datetime(2026, 9, 1, 9, 29, tzinfo=dt.UTC)
_END = dt.datetime(2026, 9, 1, 9, 31, tzinfo=dt.UTC)


@dataclasses.dataclass(slots=True)
class _DelayedRefresh:
    """Keep the shared lock held while the scenario creates its squash."""

    locks: contextlib.ExitStack = dataclasses.field(
        default_factory=contextlib.ExitStack
    )
    attempted: threading.Event = dataclasses.field(default_factory=threading.Event)
    errors: list[BaseException] = dataclasses.field(default_factory=list)
    thread: threading.Thread | None = None
    record: stack_records.StackRecord | None = None

    def enqueue(self, scenario: WheresatScenario) -> None:
        """Start a refresh that waits for the lock already held by this fixture."""
        old = stored_record(scenario)
        with scenario.repo() as repo:
            self.locks.enter_context(stack_record_lock.record_lock(repo))
            target = repo.commit("origin/HEAD").hexsha
        self.record = dataclasses.replace(
            old,
            evidence=stack_records.EVIDENCE_REFRESHED,
            recorded_target=target,
            recorded_at=_START,
        )

        def refresh() -> None:
            """Attempt the production write while the fixture holds its lock."""
            try:
                with scenario.repo() as repo:
                    writer = stack_writes.GitStackRecordWriter(repo)
                    self.attempted.set()
                    assert self.record is not None, "the fixture prepared its refresh"
                    writer.refresh(
                        self.record,
                        old.base,
                        expected_record=old,
                        completion_clock=lambda: _END,
                    )
            except BaseException as exc:  # ruff: ignore[catch-exception-or-base-exception] - surfaced by finish assertions
                self.errors.append(exc)

        self.thread = threading.Thread(target=refresh)
        self.thread.start()
        assert self.attempted.wait(timeout=10), (
            "the refresh attempted admission before squash"
        )

    def finish(self) -> None:
        """Release the lock and require the delayed writer to finish successfully."""
        self.locks.close()
        if self.thread is not None:
            self.thread.join(timeout=10)
            assert not self.thread.is_alive(), "the delayed writer finished"
        assert not self.errors, self.errors


def _record_gate_outcomes(
    journey: Journey, capsys: pytest.CaptureFixture[str]
) -> list[wheresat_records.GateResult]:
    """Run the command and retain production refreshed-record gate answers."""
    judged: list[wheresat_records.GateResult] = []
    original = wheresat_gates.gate_results

    def observe(
        request: wheresat_records.BoundaryRequest,
        candidate: wheresat_records.Candidate,
        facts: wheresat_records.GraphFacts,
        parent: wheresat_records.ParentPullRequest | None,
    ) -> tuple[wheresat_records.GateResult, ...]:
        """Retain the production record-gate outcome during command execution."""
        gates = original(request, candidate, facts, parent)
        if candidate.kind is wheresat_records.EvidenceKind.STACK_RECORD_REFRESHED:
            judged.extend(
                one
                for one in gates
                if one.name is wheresat_records.GateName.RECORD_NOT_SUPERSEDED
            )
        return gates

    with mock.patch.object(wheresat_policy, "gate_results", observe):
        result = journey.run(
            wheresat.WheresatOptions(parent=PULL_REQUEST, json=True), capsys
        )
    assert result.exit_code == Status.ESTABLISHED, result.stderr
    return judged


def test_squash_during_lock_wait_does_not_demote_the_record(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A merge between refresh invocation and primary write overlaps the interval."""
    waiting = _DelayedRefresh()
    try:
        journey = squashed(tmp_path, before_merge=waiting.enqueue)
    finally:
        waiting.finish()
    stored = stored_record(journey.scenario)
    assert stored.recorded_at == _START, "the writer stores the supplied start"
    assert stored.recorded_until == _END, "the primary write has a completion bound"
    assert waiting.record is not None, "the fixture prepared a refresh"
    assert stored == dataclasses.replace(waiting.record, recorded_until=_END), stored
    judged = _record_gate_outcomes(journey, capsys)
    assert judged, "the production command assessed the refreshed record"
    assert all(
        one.outcome is wheresat_records.GateOutcome.INDETERMINATE
        and one.ordering_uncertainty == "overlapping"
        for one in judged
    ), "the overlapping squash leaves the record pending instead of demoting it"
