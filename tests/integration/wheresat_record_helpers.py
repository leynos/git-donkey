"""Shared helpers for the ``git wheresat --record`` integration suites.

Each checkout these tests build was itself stacked with ``git donkey``, which
writes a birth record and records that write under the same operation, so a
run's trace is sliced out of the recorder rather than read whole. The record
suites also share the command invocation and the read-back of the record it
writes, so both suites name the same operation rather than restating it.
"""

from __future__ import annotations

import dataclasses
import typing as typ

import pytest

from git_donkey import stack_records, stack_store, wheresat
from tests.integration.wheresat_helpers import CHILD, run_wheresat_in

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey import observability
    from tests.integration.wheresat_helpers import (
        Where,
        WheresatRun,
        WheresatScenario,
    )
    from tests.observability_helpers import RecordingRecorder

_RECORD_OPERATION: typ.Final[observability.Operation] = "stack_record_write"
"""Operation a refreshed record is recorded under."""


@dataclasses.dataclass(frozen=True, slots=True)
class RecordTrace:
    """The record write one run of the command recorded, and nothing else.

    Attributes
    ----------
    outcomes : tuple[observability.Outcome, ...]
        What became of the write, in the order the run reported it.
    error_kinds : tuple[observability.ErrorKind, ...]
        Which bounded failures the write met, in order.
    timed : bool
        Whether the run spent time inside the write, which it only does once the
        write has started.

    """

    outcomes: tuple[observability.Outcome, ...]
    error_kinds: tuple[observability.ErrorKind, ...]
    timed: bool


def traced(
    recorder: RecordingRecorder,
    run: cabc.Callable[[], WheresatRun],
) -> tuple[WheresatRun, RecordTrace]:
    """Run ``run`` and return what it reported and the record write it recorded.

    Parameters
    ----------
    recorder : RecordingRecorder
        The recorder installed for the test.
    run : collections.abc.Callable[[], WheresatRun]
        The command line to run, as a callable returning what it reported.

    Returns
    -------
    tuple[WheresatRun, RecordTrace]
        What the command line reported, and the write's outcomes and error
        kinds with whether it was timed.

    """
    first = len(recorder.observations)
    recorded_spans = len(recorder.spans)
    reported = run()
    written = [
        observation
        for observation in recorder.observations[first:]
        if observation.operation == _RECORD_OPERATION
    ]
    trace = RecordTrace(
        outcomes=tuple(observation.outcome for observation in written),
        error_kinds=tuple(
            observation.error_kind
            for observation in written
            if observation.error_kind is not None
        ),
        timed=any(
            span.operation == _RECORD_OPERATION
            for span in recorder.spans[recorded_spans:]
        ),
    )
    return reported, trace


def run_record(
    scenario: WheresatScenario,
    capsys: pytest.CaptureFixture[str],
    *,
    expected: str | None = None,
    where: Where = "worktree",
) -> WheresatRun:
    """Run ``--record`` with an optional expectation, and return what it reported.

    Parameters
    ----------
    scenario : WheresatScenario
        Checkout the command is run in.
    capsys : pytest.CaptureFixture[str]
        Capture fixture the command's streams are read from.
    expected : str | None, optional
        Commit expected to be at the anchor ref, if any.
    where : Where, optional
        Which checkout the command is run from.

    Returns
    -------
    WheresatRun
        The run's streams, status, and machine-readable envelope.

    """
    return run_wheresat_in(
        scenario,
        wheresat.WheresatOptions(record=True, expected_old=expected),
        capsys,
        where=where,
    )


def stored_record(scenario: WheresatScenario) -> stack_records.StackRecord:
    """Return the child's record as the store reads it back.

    Parameters
    ----------
    scenario : WheresatScenario
        Checkout whose child record is read.

    Returns
    -------
    stack_records.StackRecord
        The record stored for the scenario's child branch.

    """
    with scenario.repo() as repo:
        result = stack_store.GitStackRecordReader(repo).read(CHILD)
    match result:
        case stack_records.StackRecord() as record:
            return record
        case other:
            pytest.fail(f"expected {CHILD!r} to hold a record, got {other!r}")
