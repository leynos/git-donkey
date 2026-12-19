"""Fetch the identified parent pull request's head into its durable cache ref.

The head is the whole of what a run reasons about the parent's history from.
This module owns the parent-head fetch and the faults that say why a run has no
head, taking a :class:`~git_donkey.wheresat_refs.WheresatRefWriter` port and a
remote name rather than a bare repository, so the fetch unit can be exercised
with a writer double.
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git_donkey import observability, stack_records, wheresat_records, wheresat_refs
from git_donkey.wheresat_write_trace import observe

_FETCH_OPERATION: typ.Final[observability.Operation] = "evidence_fetch"
"""Operation a run's fetch of the parent's head is recorded under."""

_NO_FETCH: typ.Final = (
    "the parent's head was not fetched: --no-fetch was given and the durable "
    "cache holds no head for it; the cache is filled by a run that may fetch, "
    "so run once without --no-fetch to fill it"
)
"""Why a ``--no-fetch`` run whose cache misses has no head to reason from."""

_NO_REMOTE: typ.Final = (
    "the parent's head was not fetched: no configured remote names "
    "{repository}, the repository the pull request's head lives in, so the "
    "head could not be fetched from its own repository; add that repository as "
    "a remote, or pass --offline to work from local evidence alone"
)
"""Why a head in a repository no remote names was not fetched."""

_NO_HEAD: typ.Final = (
    "the parent's head was not fetched: {identity} could not be fetched from "
    "the remote {remote!r} and the run has no evidence of where the parent's "
    "work begins without it"
)
"""Why the head could not be fetched from the repository that holds it."""

_NO_HEAD_REF: typ.Final = (
    "the parent's head was not fetched: the cache ref for a parent in "
    "{repository} cannot be built, because GitHub allows a repository name "
    "that begins with a dot and Git allows no ref component that does, so the "
    "run has no evidence of where the parent's work begins"
)
"""Why a parent whose repository cannot name a cache ref has no head."""

_MOVED_HEAD: typ.Final = (
    "the parent's head was not used: {identity} reports its head as {reported} "
    "but fetching it produced {fetched}, so the head moved while the run was "
    "reading it; run again to read the pull request as it now is"
)
"""Why a fetched head the payload no longer names was refused."""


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
    fault : str | None
        Why the head is not in hand, or ``None`` when it is.
    error_kind : observability.ErrorKind | None
        The bounded class of that failure, for the run's observation.

    """

    parent: wheresat_records.ParentPullRequest | None = None
    fault: str | None = None
    error_kind: observability.ErrorKind | None = None


def fetch_parent_head(
    writer: wheresat_refs.WheresatRefWriter,
    parent: wheresat_records.ParentPullRequest,
    *,
    remote: str | None,
    no_fetch: bool,
) -> ParentHeadFetch:
    """Fetch the identified parent's head, or say why the run has none.

    The head is fetched into the durable cache ref and nowhere else. A cache
    that already holds the commit the payload reports is the answer without a
    fetch, and that check comes before ``--no-fetch`` rather than after it: a
    second run on the same pull request performs no transport at all, so a run
    that may not use the network can still reason from the head a previous run
    brought down.

    The fetched commit is held to the payload's ``head_sha`` rather than
    believed, because the boundary this run is about to establish would
    otherwise be a boundary for a commit the pull request no longer names.

    Parameters
    ----------
    writer : wheresat_refs.WheresatRefWriter
        The command's only writing surface.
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
        The payload with ``head_fetched_from`` set, or the reason the run has
        no head to reason from.

    """
    destination = _cache_destination(parent)
    if destination is None:
        return _unnamed_head(parent)
    if writer.commit_at(destination) == parent.head_sha:
        observe(_FETCH_OPERATION, "success")
        return _fetched(parent)
    if no_fetch:
        observe(_FETCH_OPERATION, "not_requested")
        return ParentHeadFetch(fault=_NO_FETCH)
    if remote is None:
        observe(_FETCH_OPERATION, "unavailable")
        return ParentHeadFetch(
            fault=_NO_REMOTE.format(repository=parent.head_repository)
        )
    return _fetch_from(writer, parent, remote, destination)


def _fetch_from(
    writer: wheresat_refs.WheresatRefWriter,
    parent: wheresat_records.ParentPullRequest,
    remote: str,
    destination: wheresat_refs.EvidenceRef,
) -> ParentHeadFetch:
    """Return the result of fetching the head from the remote that holds it."""
    with observability.get_recorder().span(_FETCH_OPERATION):
        commit, failures = _fetched_commit(writer, parent, remote, destination)
    if commit is None:
        return _fetch_failed(parent, remote, failures)
    if commit != parent.head_sha:
        observe(_FETCH_OPERATION, "failure", error_kind="github_api_error")
        return ParentHeadFetch(
            fault=_MOVED_HEAD.format(
                identity=stack_records.identity_text(parent.identity),
                reported=parent.head_sha,
                fetched=commit,
            ),
            error_kind="github_api_error",
        )
    observe(_FETCH_OPERATION, "success")
    return _fetched(parent)


def _fetched_commit(
    writer: wheresat_refs.WheresatRefWriter,
    parent: wheresat_records.ParentPullRequest,
    remote: str,
    destination: wheresat_refs.EvidenceRef,
) -> tuple[str | None, tuple[str, ...]]:
    """Return the commit the head was fetched to, or every refusal to fetch it."""
    identity = parent.identity
    source_refs = (
        f"refs/pull/{identity.number}/head",
        f"refs/heads/{parent.head_ref}",
    )
    failures: list[str] = []
    mismatched: str | None = None
    for source_ref in source_refs:
        try:
            commit = writer.fetch_evidence(
                remote, source_ref, destination, expected=parent.head_sha
            )
        except (wheresat_refs.WheresatRefError, ValueError) as exc:
            failures.append(f"{source_ref}: {exc}")
            continue
        if commit == parent.head_sha:
            return commit, tuple(failures)
        mismatched = mismatched or commit
        failures.append(f"{source_ref}: fetched {commit}, not the reported head")
    return mismatched, tuple(failures)


def _cache_destination(
    parent: wheresat_records.ParentPullRequest,
) -> wheresat_refs.EvidenceRef | None:
    """Return the cache ref the head is fetched into, or ``None`` when none may be."""
    try:
        return wheresat_refs.parent_head_ref(parent.identity)
    except ValueError:
        return None


def _unnamed_head(parent: wheresat_records.ParentPullRequest) -> ParentHeadFetch:
    """Return the fetch result of a parent whose cache ref cannot be built."""
    observe(_FETCH_OPERATION, "failure", error_kind="git_command_error")
    reason = _NO_HEAD_REF.format(repository=parent.head_repository)
    return ParentHeadFetch(fault=reason, error_kind="git_command_error")


def _fetch_failed(
    parent: wheresat_records.ParentPullRequest,
    remote: str,
    failures: tuple[str, ...],
) -> ParentHeadFetch:
    """Return the result of a head no source ref could be fetched from."""
    observe(_FETCH_OPERATION, "failure", error_kind="git_command_error")
    reason = _NO_HEAD.format(
        identity=stack_records.identity_text(parent.identity), remote=remote
    )
    reported = "; ".join(failures)
    return ParentHeadFetch(
        fault=f"{reason}: {reported}" if reported else reason,
        error_kind="git_command_error",
    )


def _fetched(parent: wheresat_records.ParentPullRequest) -> ParentHeadFetch:
    """Return the fetch result of a head that is in hand."""
    return ParentHeadFetch(
        parent=dataclasses.replace(parent, head_fetched_from=parent.head_repository)
    )
