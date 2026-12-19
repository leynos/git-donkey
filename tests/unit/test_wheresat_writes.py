"""The ``git wheresat`` write unit exercised through its writer ports.

The record refresh, boundary retention, and parent-head fetch each reach Git
only through an injected port. These tests drive those paths with recording
doubles, so a port call is asserted directly and no repository is opened; the
real-repository integration suites remain the end-to-end checks.
"""

from __future__ import annotations

import typing as typ

from git_donkey import (
    stack_records,
    wheresat_collect,
    wheresat_parent_head,
    wheresat_records,
    wheresat_refs,
    wheresat_writes,
)
from tests.unit.wheresat_candidates import attested
from tests.unit.wheresat_helpers import (
    CHILD_TIP,
    DEFAULT_WINDOW,
    OLD_BASE,
    PARENT_HEAD,
    PR_IDENTITY,
    PR_REPOSITORY,
    parent_pull_request,
)

if typ.TYPE_CHECKING:
    from git_donkey.stack_record_ports import StackRecordReader
    from git_donkey.stack_writes import StackRecordWriter
    from git_donkey.wheresat_ports import WheresatGraph

_BRANCH = "topic"
_PARENT_BRANCH = "main"


class _RefWriter:
    """Recording double for the ref-writing port."""

    def __init__(self, *, cached: str | None = None) -> None:
        """Start with the configured cached commit, if any."""
        self.cached = cached
        self.queried: list[str] = []
        self.fetches: list[tuple[str, str, wheresat_refs.EvidenceRef, str | None]] = []
        self.retained: list[tuple[str, str]] = []
        self.record_writes: list[tuple[stack_records.StackRecord, str | None]] = []

    def commit_at(self, ref: str) -> str | None:
        """Return the configured cached commit."""
        self.queried.append(ref)
        return self.cached

    def fetch_evidence(
        self,
        remote: str,
        source_ref: str,
        destination: wheresat_refs.EvidenceRef,
        *,
        expected: str | None = None,
    ) -> str:
        """Record one fetch and return the commit the caller expects."""
        self.fetches.append((remote, source_ref, destination, expected))
        if expected is None:
            msg = "the fetch must be held to the reported head"
            raise AssertionError(msg)
        return expected

    def retain_boundary(self, branch: str, commit: str) -> str:
        """Record one retention and return the durable ref it names."""
        self.retained.append((branch, commit))
        return f"refs/wheresat/retained/{branch}"

    def release(self, op_id: str) -> None:
        """Record no release; these cases write no per-run refs."""

    def write_record(
        self, record: stack_records.StackRecord, expected_old: str | None
    ) -> None:
        """Record a direct ref-writer record write, which must not happen."""
        self.record_writes.append((record, expected_old))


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

    def refresh(self, record: stack_records.StackRecord, expected_old: str) -> None:
        """Record one compare-and-swap refresh."""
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
            target=CHILD_TIP,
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


def test_a_record_refresh_is_written_through_the_record_writer_port() -> None:
    """The refresh reaches Git only through the injected record writer."""
    context = _context()
    ref_writer = _RefWriter()
    record_writer = _RecordWriter()
    writes = wheresat_writes.WheresatWrites(
        context,
        typ.cast("wheresat_refs.WheresatRefWriter", ref_writer),
        typ.cast("StackRecordWriter", record_writer),
    )

    result = writes.record(_established(), requested=True, expected=OLD_BASE)

    assert not result, "a successful refresh leaves no warning"
    assert record_writer.refreshed == [
        (
            stack_records.StackRecord(
                branch=_BRANCH,
                parent=_record().parent,
                base=OLD_BASE,
                recorded_from=CHILD_TIP,
                evidence=stack_records.EVIDENCE_REFRESHED,
            ),
            OLD_BASE,
        )
    ], "the refresh is one compare-and-swap through the record writer port"
    assert not ref_writer.retained, "recording a stack record retains no boundary"
    assert not ref_writer.record_writes, (
        "the record refresh did not bypass the record writer port"
    )


def test_boundary_retention_is_written_through_the_ref_writer_port() -> None:
    """An unreachable boundary is retained through the injected ref writer."""
    ref_writer = _RefWriter()
    writes = wheresat_writes.WheresatWrites(
        _context(reachable=False),
        typ.cast("wheresat_refs.WheresatRefWriter", ref_writer),
        typ.cast("StackRecordWriter", _RecordWriter()),
    )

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
    writes = wheresat_writes.WheresatWrites(
        _context(reachable=True),
        typ.cast("wheresat_refs.WheresatRefWriter", ref_writer),
        typ.cast("StackRecordWriter", _RecordWriter()),
    )

    retained = writes.retain(_established())

    assert not ref_writer.retained, (
        "no retaining ref is written for a reachable boundary"
    )
    assert retained == _established(), "the assessment is returned unchanged"


def test_fetch_parent_head_fetches_only_through_the_writer_port() -> None:
    """The parent-head fetch asks the writer port to cache the reported head."""
    parent = parent_pull_request(head_fetched_from=None)
    destination = wheresat_refs.parent_head_ref(PR_IDENTITY)
    writer = _RefWriter()

    fetched = wheresat_parent_head.fetch_parent_head(
        typ.cast("wheresat_refs.WheresatRefWriter", writer),
        parent,
        remote="origin",
        no_fetch=False,
    )

    assert fetched.fault is None, "the writer port answered the fetch"
    assert fetched.parent is not None, "a fetched head carries the payload"
    assert fetched.parent.head_fetched_from == PR_REPOSITORY, (
        "and names the repository the head was fetched from"
    )
    assert writer.queried == [destination], "the cache ref is checked first"
    assert writer.fetches == [
        ("origin", f"refs/pull/{PR_IDENTITY.number}/head", destination, PARENT_HEAD)
    ], "and the pull request's own ref is fetched through the port"


def test_a_cached_parent_head_uses_the_writer_port_without_fetching() -> None:
    """A cached head is answered by the writer port with no fetch at all."""
    parent = parent_pull_request(head_fetched_from=None)
    writer = _RefWriter(cached=PARENT_HEAD)

    fetched = wheresat_parent_head.fetch_parent_head(
        typ.cast("wheresat_refs.WheresatRefWriter", writer),
        parent,
        remote="origin",
        no_fetch=False,
    )

    assert fetched.fault is None, "the cached head answers"
    assert fetched.parent is not None, "with its payload"
    assert fetched.parent.head_fetched_from == PR_REPOSITORY, (
        "and the repository the cached head came from"
    )
    assert not writer.fetches, "a cache hit performs no fetch through the port"
