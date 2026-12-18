"""Trace the stack-record write one ``git wheresat --record`` run performed.

Each checkout these tests build was itself stacked with ``git donkey``, which
writes a birth record and records that write under the same operation, so a
run's trace is sliced out of the recorder rather than read whole.
"""

from __future__ import annotations

import dataclasses
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey import observability
    from tests.integration.wheresat_helpers import WheresatRun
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
