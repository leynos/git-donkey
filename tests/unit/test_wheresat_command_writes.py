"""The command's write paths reached through injected writer factories.

``run_git_wheresat`` resolves every write dependency at its boundary: a caller
may supply factories for the ref reader, ref writer, and record writer, and the
command constructs no concrete writer unless a fetch, retention, or record
refresh needs one. These tests drive the whole command workflow with those
factories replaced by recording doubles, while the resolution and assessment
halves are stood in for so the assertion is about the write seam rather than
about Git history.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import typing as typ
from unittest import mock

from git_donkey import (
    stack_records,
    wheresat,
    wheresat_parents,
    wheresat_ports,
    wheresat_records,
    wheresat_run_policy,
)
from tests import git_repo_helpers
from tests.unit.wheresat_helpers import (
    CHILD_TIP,
    DEFAULT_WINDOW,
    OLD_BASE,
    TARGET,
    assessment_of,
    parent_pull_request,
    permissive,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from git import Repo

    from git_donkey.stack_record_ports import (
        RefName,
        StackRecordReader,
        StackRecordRefresher,
    )
    from git_donkey.wheresat_ports import (
        WheresatGraph,
        WheresatRefReader,
        WheresatRefWriter,
    )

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
        """Record no release; these runs write no per-run refs."""


class _RecordWriter:
    """Recording double for the stack record refresher port."""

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


class _Records:
    """Reader double returning one configured record and anchor."""

    def __init__(self, record: stack_records.StackRecord, anchor: str | None) -> None:
        """Return ``record`` and ``anchor`` for every branch read."""
        self._record = record
        self._anchor = anchor
        self.reads: list[str] = []
        self.anchors: list[str] = []

    def read(self, branch: str) -> stack_records.RecordResult:
        """Record a branch read and return the configured record."""
        self.reads.append(branch)
        return self._record

    def anchor(self, branch: str) -> str | None:
        """Record an anchor query and return the configured anchor commit."""
        self.anchors.append(branch)
        return self._anchor


class _Graph:
    """Graph double answering the retention and expectation questions."""

    def __init__(self, *, reachable: bool) -> None:
        """Configure whether a boundary is already retained."""
        self._reachable = reachable
        self.reachability_queries: list[str] = []

    def is_reachable_from_durable_ref(self, commit: str) -> bool:
        """Record the boundary asked about and answer from the configuration."""
        self.reachability_queries.append(commit)
        return self._reachable

    @staticmethod
    def resolve(rev: str | RefName) -> str:
        """Return an object ID unchanged, as expectation resolution needs."""
        return str(rev)


def _record() -> stack_records.StackRecord:
    """Return an existing stack record for the branch."""
    return stack_records.StackRecord(
        branch=_BRANCH,
        parent=stack_records.StackParent(branch=_PARENT_BRANCH, pull_request=None),
        base=OLD_BASE,
        recorded_from=CHILD_TIP,
        evidence="stack-record-birth",
    )


def _request() -> wheresat_records.BoundaryRequest:
    """Return the request the stubbed resolution produces."""
    return wheresat_records.BoundaryRequest(
        branch=_BRANCH,
        child_tip=CHILD_TIP,
        target=TARGET,
        parent=None,
        deep=False,
        heuristic_window=DEFAULT_WINDOW,
        offline=True,
    )


@dataclasses.dataclass(frozen=True, slots=True)
class _Setup:
    """The stubbed inputs and doubles one command-write case runs with."""

    options: wheresat.WheresatOptions
    graph: _Graph
    identified: wheresat_parents.ParentIdentification = dataclasses.field(
        default_factory=wheresat_parents.ParentIdentification
    )
    anchor: str | None = None
    ref_reader: _RefReader = dataclasses.field(default_factory=_RefReader)
    ref_writer: _RefWriter = dataclasses.field(default_factory=_RefWriter)
    record_writer: _RecordWriter = dataclasses.field(default_factory=_RecordWriter)
    assessment: wheresat_records.Assessment | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class _RunOutcome:
    """What one stubbed run produced and which factories it invoked."""

    exit_code: int
    reader_factory_calls: tuple[Repo, ...]
    ref_factory_calls: tuple[Repo, ...]
    record_factory_calls: tuple[Repo, ...]


def _run_with(repo: Repo, setup: _Setup) -> _RunOutcome:
    """Run the command over stubbed resolution and assessment."""
    records = _Records(_record(), setup.anchor)
    resolved = wheresat._Resolved(
        options=setup.options,
        repo=repo,
        graph=typ.cast("WheresatGraph", setup.graph),
        request=_request(),
        target_ref=None,
        records=typ.cast("StackRecordReader", records),
        identified=setup.identified,
    )
    reader_factory_calls: list[Repo] = []
    ref_factory_calls: list[Repo] = []
    record_factory_calls: list[Repo] = []

    def make_ref_reader(selected: Repo) -> WheresatRefReader:
        """Record a ref-reader factory call and return the double."""
        reader_factory_calls.append(selected)
        return typ.cast("WheresatRefReader", setup.ref_reader)

    def make_ref_writer(selected: Repo) -> WheresatRefWriter:
        """Record a ref-writer factory call and return the double."""
        ref_factory_calls.append(selected)
        return typ.cast("WheresatRefWriter", setup.ref_writer)

    def make_record_writer(selected: Repo) -> StackRecordRefresher:
        """Record a record-writer factory call and return the double."""
        record_factory_calls.append(selected)
        return typ.cast("StackRecordRefresher", setup.record_writer)

    assessed = (
        setup.assessment
        if setup.assessment is not None
        else assessment_of(permissive())
    )
    with (
        mock.patch.object(wheresat, "_resolve", return_value=resolved),
        mock.patch.object(
            wheresat,
            "_assess",
            return_value=(assessed, ()),
        ),
        mock.patch.object(
            wheresat_run_policy, "warnings_for_worktree", return_value=()
        ),
        mock.patch.object(
            wheresat.wheresat_remotes,
            "named_remote",
            return_value="origin",
        ),
    ):
        exit_code = wheresat.run_git_wheresat(
            setup.options,
            dependencies=wheresat.WheresatDependencies(
                repo=repo,
                graph=typ.cast("WheresatGraph", setup.graph),
                ref_reader=make_ref_reader,
                ref_writer=make_ref_writer,
                record_writer=make_record_writer,
                clock=lambda: dt.datetime(2026, 9, 1, tzinfo=dt.UTC),
            ),
        )
    return _RunOutcome(
        exit_code=exit_code,
        reader_factory_calls=tuple(reader_factory_calls),
        ref_factory_calls=tuple(ref_factory_calls),
        record_factory_calls=tuple(record_factory_calls),
    )


def test_a_parent_head_fetch_uses_the_injected_ref_writer(
    tmp_path: Path,
) -> None:
    """The parent-head fetch reads through the reader and writes through the writer."""
    ref_reader = _RefReader()
    ref_writer = _RefWriter()
    with git_repo_helpers.seed_repo(tmp_path / "repo") as repo:
        parent = parent_pull_request(head_fetched_from=None)
        setup = _Setup(
            options=wheresat.WheresatOptions(branch=_BRANCH, json=True, offline=True),
            graph=_Graph(reachable=True),
            identified=wheresat_parents.ParentIdentification(parent=parent),
            ref_reader=ref_reader,
            ref_writer=ref_writer,
        )

        outcome = _run_with(repo, setup)

    assert outcome.exit_code == 0, "the stubbed assessment establishes the boundary"
    assert outcome.reader_factory_calls == (repo,), (
        "the ref reader factory receives the run's repository"
    )
    assert outcome.ref_factory_calls == (repo,), (
        "the ref writer factory receives the run's repository"
    )
    assert not outcome.record_factory_calls, (
        "no record writer is built without --record"
    )
    assert ref_reader.queried == [parent], (
        "the cache is queried through the reader port"
    )
    assert ref_writer.fetches == [("origin", parent)], (
        "the reported parent head is fetched through the injected ref writer"
    )


def test_a_cached_parent_head_reads_without_building_a_writer(
    tmp_path: Path,
) -> None:
    """A cache hit answers through the reader and requests no write capability."""
    with git_repo_helpers.seed_repo(tmp_path / "repo") as repo:
        parent = parent_pull_request(head_fetched_from=None)
        ref_reader = _RefReader(cached=parent.head_sha)
        setup = _Setup(
            options=wheresat.WheresatOptions(branch=_BRANCH, json=True, offline=True),
            graph=_Graph(reachable=True),
            identified=wheresat_parents.ParentIdentification(parent=parent),
            ref_reader=ref_reader,
        )

        outcome = _run_with(repo, setup)

    assert outcome.exit_code == 0, "the stubbed assessment establishes the boundary"
    assert outcome.reader_factory_calls == (repo,), (
        "the read-only reader is still constructed from the run's repository"
    )
    assert not outcome.ref_factory_calls, (
        "a cache hit needs no ref writer to fetch or retain anything"
    )
    assert not outcome.record_factory_calls, (
        "no record writer is built without --record"
    )
    assert ref_reader.queried == [parent], (
        "the cache hit is read through the reader port"
    )


def test_a_no_fetch_cache_miss_reads_without_building_a_writer(
    tmp_path: Path,
) -> None:
    """A declined fetch whose cache misses likewise requests no write capability."""
    with git_repo_helpers.seed_repo(tmp_path / "repo") as repo:
        parent = parent_pull_request(head_fetched_from=None)
        ref_reader = _RefReader()
        setup = _Setup(
            options=wheresat.WheresatOptions(
                branch=_BRANCH, no_fetch=True, json=True, offline=True
            ),
            graph=_Graph(reachable=True),
            identified=wheresat_parents.ParentIdentification(parent=parent),
            ref_reader=ref_reader,
        )

        outcome = _run_with(repo, setup)

    assert outcome.exit_code == 0, "the stubbed assessment establishes the boundary"
    assert outcome.reader_factory_calls == (repo,), (
        "the read-only reader is constructed to answer the cache question"
    )
    assert not outcome.ref_factory_calls, (
        "a declined fetch never builds a ref writer without another write"
    )
    assert not outcome.record_factory_calls, (
        "no record writer is built without --record"
    )
    assert ref_reader.queried == [parent], (
        "the cache miss is read through the reader port"
    )


def test_a_record_refresh_uses_the_injected_record_writer(
    tmp_path: Path,
) -> None:
    """A recording run refreshes through the injected record refresher."""
    record_writer = _RecordWriter()
    with git_repo_helpers.seed_repo(tmp_path / "repo") as repo:
        setup = _Setup(
            options=wheresat.WheresatOptions(
                branch=_BRANCH,
                expected_old=OLD_BASE,
                record=True,
                json=True,
                offline=True,
            ),
            graph=_Graph(reachable=True),
            anchor=OLD_BASE,
            record_writer=record_writer,
        )

        outcome = _run_with(repo, setup)

    assert outcome.exit_code == 0, (
        "the record refresh succeeds through the injected writer"
    )
    assert outcome.record_factory_calls == (repo,), (
        "the record writer factory receives the repository"
    )
    assert not outcome.ref_factory_calls, (
        "a durable boundary leaves the ref writer factory uncalled"
    )
    refreshed = dataclasses.replace(
        _record(),
        evidence=stack_records.EVIDENCE_REFRESHED,
        recorded_target=TARGET,
        recorded_at=dt.datetime(2026, 9, 1, tzinfo=dt.UTC),
    )
    assert record_writer.refreshed == [(refreshed, OLD_BASE)], (
        "the refresh is one compare-and-swap through the record writer port"
    )


def test_an_unresolved_record_run_builds_no_writer(tmp_path: Path) -> None:
    """A recording run with no boundary to record builds neither writer."""
    ref_writer = _RefWriter()
    record_writer = _RecordWriter()
    with git_repo_helpers.seed_repo(tmp_path / "repo") as repo:
        setup = _Setup(
            options=wheresat.WheresatOptions(
                branch=_BRANCH,
                record=True,
                json=True,
                offline=True,
            ),
            graph=_Graph(reachable=True),
            ref_writer=ref_writer,
            record_writer=record_writer,
            assessment=wheresat_records.Unresolved(
                candidates=(),
                gates=(),
                reasons=("no candidate could establish a boundary",),
            ),
        )

        outcome = _run_with(repo, setup)

    assert outcome.exit_code == 1, "an unresolved assessment exits with status one"
    assert not outcome.ref_factory_calls, (
        "an unresolved --record run has no boundary ref to retain"
    )
    assert not outcome.record_factory_calls, (
        "an unresolved --record run writes no stack record"
    )
    assert not ref_writer.retained, "the ref writer is never asked to retain"
    assert not record_writer.refreshed, "the record writer is never asked to refresh"


def test_retention_uses_the_injected_ref_writer_without_a_record_writer(
    tmp_path: Path,
) -> None:
    """An unreachable boundary is retained through the injected ref writer."""
    ref_writer = _RefWriter()
    with git_repo_helpers.seed_repo(tmp_path / "repo") as repo:
        setup = _Setup(
            options=wheresat.WheresatOptions(branch=_BRANCH, json=True, offline=True),
            graph=_Graph(reachable=False),
            ref_writer=ref_writer,
        )

        outcome = _run_with(repo, setup)

    assert outcome.exit_code == 0, "the retained boundary remains established"
    assert outcome.ref_factory_calls == (repo,), (
        "the ref writer factory receives the repository"
    )
    assert not outcome.record_factory_calls, (
        "no record writer is built for a retention-only run"
    )
    assert ref_writer.retained == [(_BRANCH, OLD_BASE)], (
        "the injected ref writer is asked to retain the boundary"
    )


def test_a_read_only_run_builds_no_writer(
    tmp_path: Path,
) -> None:
    """A run with nothing to write never invokes either writer factory."""
    ref_writer = _RefWriter()
    record_writer = _RecordWriter()
    with git_repo_helpers.seed_repo(tmp_path / "repo") as repo:
        setup = _Setup(
            options=wheresat.WheresatOptions(branch=_BRANCH, json=True, offline=True),
            graph=_Graph(reachable=True),
            ref_writer=ref_writer,
            record_writer=record_writer,
        )

        outcome = _run_with(repo, setup)

    assert outcome.exit_code == 0, "the stubbed assessment establishes the boundary"
    assert not outcome.reader_factory_calls, "a run with no parent builds no ref reader"
    assert not outcome.ref_factory_calls, "a read-only run builds no ref writer"
    assert not outcome.record_factory_calls, "a read-only run builds no record writer"
    assert not ref_writer.fetches, "the ref writer is never asked to fetch"
    assert not record_writer.refreshed, "the record writer is never touched"
