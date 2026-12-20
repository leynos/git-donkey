"""The writes ``git wheresat`` may make, composed from their own modules.

A run is a read unless it fetched the parent's head, was asked to record, or
reported a boundary no durable ref reaches. The record refresh, boundary
retention, and parent-head fetch live in their own modules; this module is the
single value object that composes them over factories for an injected
:class:`~git_donkey.wheresat_ports.WheresatRefWriter` and record refresher, so
the command has one explicit writing surface. Each factory is invoked only when
its write is actually needed.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import typing as typ

from git_donkey.utc_clock import utc_now
from git_donkey.wheresat_boundary_retention import retain_boundary
from git_donkey.wheresat_errors import WheresatUsageError
from git_donkey.wheresat_record_refresh import refresh_record

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey import stack_record_ports, wheresat_collect, wheresat_records
    from git_donkey.wheresat_ports import WheresatRefWriter

__all__ = ["WheresatWrites"]


@dataclasses.dataclass(frozen=True, slots=True)
class WheresatWrites:
    """The writes one run may make, bound to its context and writer factories.

    Parameters
    ----------
    context : wheresat_collect.CollectionContext
        What the run resolved, and the readers a write may ask.
    writer_factory : collections.abc.Callable[[], wheresat_ports.WheresatRefWriter]
        Builds the ref-writing port a retention needs. It is invoked only when
        a boundary ref is actually written.
    records_factory : collections.abc.Callable[[], StackRecordRefresher]
        Builds the record writer a refresh needs. It is invoked only when a
        record is actually written.
    clock : collections.abc.Callable[[], datetime.datetime], optional
        UTC observation port, normally bound by command composition. Direct
        callers retain the named production UTC adapter as their default.

    """

    context: wheresat_collect.CollectionContext
    writer_factory: cabc.Callable[[], WheresatRefWriter]
    records_factory: cabc.Callable[[], stack_record_ports.StackRecordRefresher]
    clock: cabc.Callable[[], dt.datetime] = utc_now

    def record(
        self,
        assessment: wheresat_records.Assessment,
        *,
        requested: bool,
        expected: str | None,
    ) -> tuple[str, ...]:
        """Refresh the branch's stack record, and say what was left unwritten."""
        if not requested:
            return ()
        return refresh_record(
            assessment,
            expected=expected,
            context=dataclasses.replace(
                self.context,
                refresh_time=_observation_time(self.clock),
            ),
            records_factory=self.records_factory,
        )

    def retain(
        self,
        assessment: wheresat_records.Assessment,
    ) -> wheresat_records.Assessment:
        """Return the assessment with its boundary retained, if it needs retaining."""
        return retain_boundary(
            assessment,
            context=self.context,
            writer_factory=self.writer_factory,
        )


def _observation_time(
    clock: cabc.Callable[[], dt.datetime],
) -> dt.datetime:
    """Reject non-UTC clocks before constructing a record for the writer."""
    observed = clock()
    if observed.utcoffset() != dt.timedelta(0):
        message = "the refresh clock must return an aware UTC observation"
        raise WheresatUsageError(message)
    return observed
