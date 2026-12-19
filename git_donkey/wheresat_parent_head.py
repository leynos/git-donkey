"""Fetch the identified parent pull request's head into its durable cache ref.

The head is the whole of what a run reasons about the parent's history from.
This module owns the parent-head fetch and the domain faults that say why a run
has no head, taking a read-only
:class:`~git_donkey.wheresat_ports.WheresatRefReader` for the cache question
and a writer factory that is called only once a fetch is needed, rather than a
bare repository. The fetch unit can therefore be exercised with a reader and
writer double, and a cache hit or declined fetch holds no write capability. The
ref adapter owns the cache and source ref spelling; the operator wording that
names a command-line option belongs to the command adapter.
"""

from __future__ import annotations

import dataclasses
import enum
import typing as typ

from git_donkey import observability, stack_records, wheresat_records
from git_donkey.wheresat_errors import WheresatRefError
from git_donkey.wheresat_write_trace import observe

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey.wheresat_ports import WheresatRefReader, WheresatRefWriter

_FETCH_OPERATION: typ.Final[observability.Operation] = "evidence_fetch"
"""Operation a run's fetch of the parent's head is recorded under."""


class ParentHeadFaultKind(enum.StrEnum):
    """The domain reason a run has no parent head in hand."""

    NOT_REQUESTED = "not-requested"
    """The run declined a fetch and the durable cache held no head."""
    NO_REMOTE = "no-remote"
    """No configured remote names the repository the head lives in."""
    UNNAMEABLE_CACHE = "unnameable-cache"
    """The parent's repository cannot name a durable cache ref."""
    UNFETCHED = "unfetched"
    """No source ref at the chosen remote supplied a head."""
    MOVED_HEAD = "moved-head"
    """The fetched commit is not the head the pull request reports."""


@dataclasses.dataclass(frozen=True, slots=True)
class ParentHeadFault:
    """Why the parent's head is unavailable, in domain terms.

    Parameters
    ----------
    kind : ParentHeadFaultKind
        The kind of refusal.
    repository : str, optional
        Repository whose cache ref or remote is in question.
    pull_request : str, optional
        ``OWNER/REPOSITORY#NUMBER`` spelling of the parent pull request.
    remote : str | None, optional
        Name of the remote that was asked, or ``None`` when none was asked.
    reported : str | None, optional
        Head commit the pull request reports, for a moved head.
    fetched : str | None, optional
        Head commit the remote actually supplied, for a moved head.
    failures : tuple[str, ...], optional
        Per-source failure details collected while fetching.

    """

    kind: ParentHeadFaultKind
    repository: str = ""
    pull_request: str = ""
    remote: str | None = None
    reported: str | None = None
    fetched: str | None = None
    failures: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class ParentHeadFetch:
    """What a run obtained for the parent's head, and what it could not.

    The head is carried as the payload rather than as a commit, because the
    fetch's other result is a field of it: ``head_fetched_from`` names the
    repository the commit came from, which is what gate 1 reads to tell a head
    that is still where the pull requests says it is from one that has been
    rebuilt. The two are set together or not at all, so a caller that has a
    commit has the field that goes with it.

    Parameters
    ----------
    parent : wheresat_records.ParentPullRequest | None
        The payload with ``head_fetched_from`` set, when the head is in hand.
    fault : ParentHeadFault | None
        The domain reason the head is not in hand, or ``None`` when it is.
    error_kind : observability.ErrorKind | None
        The bounded class of that failure, for the run's observation.

    """

    parent: wheresat_records.ParentPullRequest | None = None
    fault: ParentHeadFault | None = None
    error_kind: observability.ErrorKind | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class ParentHeadRefs:
    """The ref ports one parent-head fetch uses.

    Parameters
    ----------
    reader : wheresat_ports.WheresatRefReader
        Read-only cache port queried for the parent's cached head.
    writer_factory : collections.abc.Callable[[], wheresat_ports.WheresatRefWriter]
        Factory for the ref writer, invoked only when the cache misses and the
        run may fetch.

    """

    reader: WheresatRefReader
    writer_factory: cabc.Callable[[], WheresatRefWriter]


def fetch_parent_head(
    refs: ParentHeadRefs,
    parent: wheresat_records.ParentPullRequest,
    *,
    remote: str | None,
    no_fetch: bool,
) -> ParentHeadFetch:
    """Fetch the identified parent's head, or say why the run has none.

    The head is fetched into the durable cache ref and nowhere else. A cache
    that already holds the commit the payload reports is the answer without a
    fetch, and that check comes before the run's decision not to fetch rather
    than after it: a second run on the same pull request performs no transport
    at all, so a run that may not use the network can still reason from the
    head a previous run brought down.

    The fetched commit is held to the payload's ``head_sha`` rather than
    believed, because the boundary this run is about to establish would
    otherwise be a boundary for a commit the pull request no longer names.

    Parameters
    ----------
    refs : ParentHeadRefs
        The read-only cache port and the lazily constructed writer factory.
    parent : wheresat_records.ParentPullRequest
        The parent pull request the ladder identified, as the forge reported
        it.
    remote : str | None
        Name of the configured remote naming the head's repository, or
        ``None`` when no configured remote names it.
    no_fetch : bool
        Whether the run was told not to fetch. Such a run whose cache misses
        has no head, and says so rather than reaching for the network.

    Returns
    -------
    ParentHeadFetch
        The payload with ``head_fetched_from`` set, or the domain fault saying
        why the run has no head to reason from.

    """
    try:
        cached = refs.reader.cached_pull_request_head(parent)
    except WheresatRefError:
        return _unnamed_head(parent)
    if cached == parent.head_sha:
        observe(_FETCH_OPERATION, "success")
        return _fetched(parent)
    if no_fetch:
        observe(_FETCH_OPERATION, "not_requested")
        return ParentHeadFetch(
            fault=ParentHeadFault(kind=ParentHeadFaultKind.NOT_REQUESTED)
        )
    if remote is None:
        observe(_FETCH_OPERATION, "unavailable")
        return ParentHeadFetch(
            fault=ParentHeadFault(
                kind=ParentHeadFaultKind.NO_REMOTE,
                repository=parent.head_repository,
            )
        )
    return _fetch_from(refs.writer_factory, parent, remote)


def _fetch_from(
    writer_factory: cabc.Callable[[], WheresatRefWriter],
    parent: wheresat_records.ParentPullRequest,
    remote: str,
) -> ParentHeadFetch:
    """Return the result of fetching the head from the remote that holds it."""
    writer = writer_factory()
    with observability.get_recorder().span(_FETCH_OPERATION):
        fetched = writer.fetch_pull_request_head(remote, parent)
    if fetched.commit is None:
        return _fetch_failed(parent, remote, fetched.failures)
    if fetched.commit != parent.head_sha:
        observe(_FETCH_OPERATION, "failure", error_kind="github_api_error")
        return ParentHeadFetch(
            fault=ParentHeadFault(
                kind=ParentHeadFaultKind.MOVED_HEAD,
                pull_request=stack_records.identity_text(parent.identity),
                reported=parent.head_sha,
                fetched=fetched.commit,
            ),
            error_kind="github_api_error",
        )
    observe(_FETCH_OPERATION, "success")
    return _fetched(parent)


def _unnamed_head(parent: wheresat_records.ParentPullRequest) -> ParentHeadFetch:
    """Return the fetch result of a parent whose cache ref cannot be built."""
    observe(_FETCH_OPERATION, "failure", error_kind="git_command_error")
    return ParentHeadFetch(
        fault=ParentHeadFault(
            kind=ParentHeadFaultKind.UNNAMEABLE_CACHE,
            repository=parent.head_repository,
        ),
        error_kind="git_command_error",
    )


def _fetch_failed(
    parent: wheresat_records.ParentPullRequest,
    remote: str,
    failures: tuple[str, ...],
) -> ParentHeadFetch:
    """Return the result of a head no source ref could be fetched from."""
    observe(_FETCH_OPERATION, "failure", error_kind="git_command_error")
    return ParentHeadFetch(
        fault=ParentHeadFault(
            kind=ParentHeadFaultKind.UNFETCHED,
            pull_request=stack_records.identity_text(parent.identity),
            remote=remote,
            failures=failures,
        ),
        error_kind="git_command_error",
    )


def _fetched(parent: wheresat_records.ParentPullRequest) -> ParentHeadFetch:
    """Return the fetch result of a head that is in hand."""
    return ParentHeadFetch(
        parent=dataclasses.replace(parent, head_fetched_from=parent.head_repository)
    )
