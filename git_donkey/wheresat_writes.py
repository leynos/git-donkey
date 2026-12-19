"""The writes ``git wheresat`` may make, composed from their own modules.

A run is a read unless it fetched the parent's head, was asked to record, or
reported a boundary no durable ref reaches. The record refresh, boundary
retention, and parent-head fetch live in their own modules; this module is the
single value object that composes them over an injected ``WheresatRefWriter``
and record writer, so the command has one explicit writing surface.
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git_donkey.wheresat_boundary_retention import retain_boundary
from git_donkey.wheresat_record_refresh import refresh_record

if typ.TYPE_CHECKING:
    from git_donkey import (
        stack_writes,
        wheresat_collect,
        wheresat_records,
        wheresat_refs,
    )

__all__ = ["WheresatWrites"]


@dataclasses.dataclass(frozen=True, slots=True)
class WheresatWrites:
    """The writes one run may make, bound to its context and injected writers.

    Parameters
    ----------
    context : wheresat_collect.CollectionContext
        What the run resolved, and the readers a write may ask.
    writer : wheresat_refs.WheresatRefWriter
        The ref-writing port every ref write is put through.
    records : stack_writes.StackRecordWriter
        The record writer the record refresh is put through.

    """

    context: wheresat_collect.CollectionContext
    writer: wheresat_refs.WheresatRefWriter
    records: stack_writes.StackRecordWriter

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
            context=self.context,
            records=self.records,
        )

    def retain(
        self,
        assessment: wheresat_records.Assessment,
    ) -> wheresat_records.Assessment:
        """Return the assessment with its boundary retained, if it needs retaining."""
        return retain_boundary(
            assessment,
            context=self.context,
            writer=self.writer,
        )
