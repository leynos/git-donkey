"""The ``git wheresat`` write unit exercised through its writer ports.

The record refresh, boundary retention, and parent-head fetch each reach Git
only through an injected port. These tests drive those paths with recording
doubles, so a port call is asserted directly and no repository is opened; the
real-repository integration suites remain the end-to-end checks.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import typing as typ

import pytest

from git_donkey import (
    stack_records,
    wheresat_collect,
    wheresat_errors,
    wheresat_parent_head,
    wheresat_ports,
    wheresat_records,
    wheresat_writes,
)
from tests.unit.wheresat_candidates import attested
from tests.unit.wheresat_helpers import (
    CHILD_TIP,
    DEFAULT_WINDOW,
    OLD_BASE,
    PARENT_HEAD,
    PR_REPOSITORY,
    TARGET,
    parent_pull_request,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey.stack_record_ports import (
        StackRecordReader,
        StackRecordRefresher,
    )
    from git_donkey.wheresat_ports import WheresatGraph
    from tests.observability_helpers import RecordingRecorder

_BRANCH = "topic"
_PARENT_BRANCH = "main"


class _RefReader:
    """Recording double for the read-only ref cache port."""

    def __init__(self, *, cached: str | None = None) -> None:
        """Start with the configured cached commit, if any."""
        self.cached = cached
        self.queried: list[wheresat_records.ParentPullRequest] = []

    def cached_pull_request_head(
        self, parent: wheresat_records.ParentPullRequest
    ) -> str | None:
        """Record a cache query and return the configured cached commit."""
        self.queried.append(parent)
        return self.cached


class _RefWriter:
    """Recording double for the ref-writing port."""

    def __init__(self) -> None:
        """Start with no writes recorded."""
        self.fetches: list[tuple[str, wheresat_records.ParentPullRequest]] = []
        self.retained: list[tuple[str, str]] = []

    def fetch_pull_request_head(
        self, remote: str, parent: wheresat_records.ParentPullRequest
    ) -> wheresat_ports.PullRequestHeadFetch:
        """Record one fetch and answer with the head the payload reports."""
        self.fetches.append((remote, parent))
        return wheresat_ports.PullRequestHeadFetch(commit=parent.head_sha)

    def retain_boundary(self, branch: str, commit: str) -> str:
        """Record one retention and return the durable ref it names."""
        self.retained.append((branch, commit))
        return f"refs/wheresat/retained/{branch}"

    def release(self, op_id: str) -> None:
        """Record no release; these cases write no per-run refs."""


class _Records:
    """Reader double returning one configured record and anchor."""

    def __init__(self, record: stack_records.StackRecord, anchor: str | None) -> None:
        """Return ``record`` and ``anchor`` for every branch read."""
        self._record = record
        self._anchor = anchor
        self.queries: list[str] = []

    def read(self, branch: str) -> stack_records.RecordResult:
        """Record a branch read and return the configured record."""
        self.queries.append(branch)
        return self._record

    def anchor(self, branch: str) -> str | None:
        """Record an anchor read and return the configured anchor commit."""
        self.queries.append(branch)
        return self._anchor


class _RecordWriter:
    """Recording double for the stack record writer port."""

    def __init__(self) -> None:
        """Start with no writes recorded."""
        self.refreshed: list[tuple[stack_records.StackRecord, str]] = []

    def refresh(
        self,
        record: stack_records.StackRecord,
        expected_old: str,
        *,
        expected_record: stack_records.StackRecord,
        completion_clock: cabc.Callable[[], dt.datetime],
    ) -> None:
        """Record one compare-and-swap refresh."""
        assert expected_record == _record(), "guard the complete observed record"
        self.refreshed.append((record, expected_old))


class _Graph:
    """Graph double answering only the retention reachability question."""

    def __init__(self, *, reachable: bool) -> None:
        """Configure whether a boundary is already retained."""
        self._reachable = reachable
        self.questions: list[str] = []

    def is_reachable_from_durable_ref(self, commit: str) -> bool:
        """Record a reachability question and answer from the configuration."""
        self.questions.append(commit)
        return self._reachable


def _record() -> stack_records.StackRecord:
    """Return an existing stack record for the branch."""
    return stack_records.StackRecord(
        branch=_BRANCH,
        parent=stack_records.StackParent(branch=_PARENT_BRANCH, pull_request=None),
        base=OLD_BASE,
        recorded_from=CHILD_TIP,
        evidence="stack-record-birth",
    )


def _context(*, reachable: bool = False) -> wheresat_collect.CollectionContext:
    """Return a collection context over the port doubles."""
    return wheresat_collect.CollectionContext(
        request=wheresat_records.BoundaryRequest(
            branch=_BRANCH,
            child_tip=CHILD_TIP,
            target=TARGET,
            parent=None,
            deep=False,
            heuristic_window=DEFAULT_WINDOW,
            offline=True,
        ),
        target_ref=None,
        parent=None,
        graph=typ.cast("WheresatGraph", _Graph(reachable=reachable)),
        records=typ.cast("StackRecordReader", _Records(_record(), OLD_BASE)),
    )


def _established() -> wheresat_records.Established:
    """Return an attested boundary the write unit can record or retain."""
    return wheresat_records.Established(
        old_base=OLD_BASE,
        support=(attested(OLD_BASE),),
        included=(),
        excluded=(),
        included_truncated=False,
        excluded_truncated=False,
        gates=(),
        durable_ref=None,
    )


def _writes(
    context: wheresat_collect.CollectionContext,
    ref_writer: _RefWriter,
    record_writer: _RecordWriter,
) -> wheresat_writes.WheresatWrites:
    """Return a write unit whose factories build the recording doubles."""

    def make_ref_writer() -> wheresat_ports.WheresatRefWriter:
        """Build the ref-writing double."""
        return typ.cast("wheresat_ports.WheresatRefWriter", ref_writer)

    def make_record_writer() -> StackRecordRefresher:
        """Build the record-writing double."""
        return typ.cast("StackRecordRefresher", record_writer)

    return wheresat_writes.WheresatWrites(
        context,
        make_ref_writer,
        make_record_writer,
        clock=lambda: dt.datetime(2026, 9, 1, tzinfo=dt.UTC),
    )


def test_a_record_refresh_is_written_through_the_record_writer_port() -> None:
    """The refresh reaches Git only through the injected record writer."""
    context = _context()
    ref_writer = _RefWriter()
    record_writer = _RecordWriter()
    writes = _writes(context, ref_writer, record_writer)

    result = writes.record(_established(), requested=True, expected=OLD_BASE)

    assert not result, "a successful refresh leaves no warning"
    refreshed = dataclasses.replace(
        _record(),
        evidence=stack_records.EVIDENCE_REFRESHED,
        recorded_target=TARGET,
        recorded_at=dt.datetime(2026, 9, 1, tzinfo=dt.UTC),
    )
    assert record_writer.refreshed == [(refreshed, OLD_BASE)], (
        "the refresh is one compare-and-swap through the record writer port"
    )
    assert not ref_writer.retained, "recording a stack record retains no boundary"


def test_boundary_retention_is_written_through_the_ref_writer_port() -> None:
    """An unreachable boundary is retained through the injected ref writer."""
    ref_writer = _RefWriter()
    writes = _writes(_context(reachable=False), ref_writer, _RecordWriter())

    retained = writes.retain(_established())

    assert ref_writer.retained == [(_BRANCH, OLD_BASE)], (
        "the ref writer port is asked to retain the established boundary"
    )
    assert isinstance(retained, wheresat_records.Established), (
        "a retained boundary remains established"
    )
    assert retained.durable_ref == f"refs/wheresat/retained/{_BRANCH}", (
        "and the assessment names the ref the writer returned"
    )


def test_a_reachable_boundary_does_not_reach_the_ref_writer_port() -> None:
    """A boundary a durable ref already reaches leaves the writer untouched."""
    ref_writer = _RefWriter()
    writes = _writes(_context(reachable=True), ref_writer, _RecordWriter())

    retained = writes.retain(_established())

    assert not ref_writer.retained, (
        "no retaining ref is written for a reachable boundary"
    )
    assert retained == _established(), "the assessment is returned unchanged"


def _refs(
    reader: _RefReader, writer: _RefWriter, *, constructed: list[_RefWriter]
) -> wheresat_parent_head.ParentHeadRefs:
    """Return parent-head ref ports whose writer is built only on demand."""

    def make_writer() -> wheresat_ports.WheresatRefWriter:
        """Record a writer construction and return the writing double."""
        constructed.append(writer)
        return typ.cast("wheresat_ports.WheresatRefWriter", writer)

    return wheresat_parent_head.ParentHeadRefs(
        reader=typ.cast("wheresat_ports.WheresatRefReader", reader),
        writer_factory=make_writer,
    )


def test_fetch_parent_head_fetches_only_through_the_writer_port() -> None:
    """The parent-head fetch reads the cache then asks the writer to fetch."""
    parent = parent_pull_request(head_fetched_from=None)
    reader = _RefReader()
    writer = _RefWriter()
    constructed: list[_RefWriter] = []

    fetched = wheresat_parent_head.fetch_parent_head(
        _refs(reader, writer, constructed=constructed),
        parent,
        remote="origin",
        no_fetch=False,
    )

    assert fetched.fault is None, "the writer port answered the fetch"
    assert fetched.parent is not None, "a fetched head carries the payload"
    assert fetched.parent.head_fetched_from == PR_REPOSITORY, (
        "and names the repository the head was fetched from"
    )
    assert reader.queried == [parent], "the cache is checked for the parent first"
    assert constructed == [writer], "the writer is built only once a fetch is needed"
    assert writer.fetches == [("origin", parent)], (
        "and the pull request's head is fetched through the port"
    )


def test_a_cached_parent_head_uses_the_reader_without_fetching_or_writing() -> None:
    """A cached head is answered by the reader with no writer constructed."""
    parent = parent_pull_request(head_fetched_from=None)
    reader = _RefReader(cached=PARENT_HEAD)
    writer = _RefWriter()
    constructed: list[_RefWriter] = []

    fetched = wheresat_parent_head.fetch_parent_head(
        _refs(reader, writer, constructed=constructed),
        parent,
        remote="origin",
        no_fetch=False,
    )

    assert fetched.fault is None, "the cached head answers"
    assert fetched.parent is not None, "with its payload"
    assert fetched.parent.head_fetched_from == PR_REPOSITORY, (
        "and the repository the cached head came from"
    )
    assert reader.queried == [parent], "the cache is read through the reader port"
    assert not constructed, "a cache hit constructs no writer"
    assert not writer.fetches, "a cache hit performs no fetch through the port"


def test_a_no_fetch_cache_miss_uses_the_reader_without_constructing_a_writer() -> None:
    """A declined fetch whose cache misses builds no writer at all."""
    parent = parent_pull_request(head_fetched_from=None)
    reader = _RefReader()
    writer = _RefWriter()
    constructed: list[_RefWriter] = []

    fetched = wheresat_parent_head.fetch_parent_head(
        _refs(reader, writer, constructed=constructed),
        parent,
        remote="origin",
        no_fetch=True,
    )

    assert fetched.parent is None, "a run that may not fetch has no head"
    assert fetched.fault is not None, "and reports why the head is unavailable"
    assert fetched.fault.kind is (
        wheresat_parent_head.ParentHeadFaultKind.NOT_REQUESTED
    ), f"the refusal should name the declined fetch; it is {fetched.fault!r}"
    assert reader.queried == [parent], "the cache is read through the reader port"
    assert not constructed, "a declined fetch constructs no writer"
    assert not writer.fetches, "and never asks the writer to fetch"


def test_malformed_observation_keeps_its_diagnostic_and_category(
    recording_recorder: RecordingRecorder,
) -> None:
    """Preserve a captured failure when other evidence establishes the boundary."""
    context = dataclasses.replace(
        _context(),
        observed_record=stack_records.RecordMalformed("initial Git read failed"),
    )
    writer = _RecordWriter()
    writes = _writes(context, _RefWriter(), writer)

    with pytest.raises(
        wheresat_errors.WheresatUsageError, match="initial Git read failed"
    ):
        writes.record(_established(), requested=True, expected=OLD_BASE)

    assert not writer.refreshed, "an unreadable observation cannot be written"
    assert recording_recorder.error_kinds("stack_record_write") == [
        "stack_record_malformed"
    ], "the refusal retains its bounded diagnostic category"


def test_write_composition_requires_an_explicit_clock() -> None:
    """The lower write surface has no independent wall-clock default."""
    construct = typ.cast(
        "cabc.Callable[..., wheresat_writes.WheresatWrites]",
        wheresat_writes.WheresatWrites,
    )
    with pytest.raises(TypeError, match="clock"):
        construct(_context(), _RefWriter, _RecordWriter)
