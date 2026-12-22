"""Read fork-point evidence while detecting changes to its live reflog.

A live reflog can move during a query and supply a fork point from a different
state than the pinned merge base. For issue #214, this adapter compares the
upstream reflog before and after the query, raising ``WheresatGraphError`` if
it changes. ``None`` means that an unchanged reflog supplies no fork point,
or that no reflog exists to establish consistency across the query. A ref
without a reflog can move away and back without leaving an observable trace.

``wheresat_graph.GitWheresatGraph`` delegates its graph-port query here. The
collector in ``wheresat_collect`` consumes the answer as corroborating evidence
and delegates target checks to ``wheresat_target_observation``. That unit
compares the snapshot captured before resolution with observations around the
complete query.
Tombstone refs keep their own identity. This module depends on
``wheresat_errors`` for failures, ``wheresat_git_failures`` for Git diagnostics,
and ``wheresat_shallowness`` to refuse incomplete history. Pure policy and
domain-error modules must use the graph port without importing this adapter.
"""

from __future__ import annotations

import typing as typ

from git import GitCommandError, Repo

from git_donkey._constants import GIT_ANSWERED_NO, GIT_ANSWERED_YES, OFFLINE_GIT_ENV
from git_donkey.wheresat_errors import ShallowHistoryError, WheresatGraphError
from git_donkey.wheresat_git_failures import failure_line
from git_donkey.wheresat_shallowness import is_shallow, shallow_refusal

if typ.TYPE_CHECKING:
    from git_donkey.stack_record_ports import RefName


def fork_point(
    repo: Repo, upstream_ref: RefName, head: str, *, offline: bool = False
) -> str | None:
    """Return a fork point only when its reflog is unchanged across the query.

    Parameters
    ----------
    repo : Repo
        Repository whose reflog and history are read.
    upstream_ref : RefName
        Ref identifying the reflog used as evidence.
    head : str
        Child commit whose fork point is sought.
    offline : bool, optional
        Whether lazy fetching must be disabled.

    Returns
    -------
    str | None
        Fork-point commit, or ``None`` when the reflog is absent or supplies none.

    Raises
    ------
    ShallowHistoryError
        If a graft makes traversal incomplete.
    WheresatGraphError
        If the reflog changes or Git cannot answer either query.

    """
    upstream = str(upstream_ref)
    question = f"cannot trust a fork point of {head} and {upstream}"
    _refuse_if_shallow(repo, question, offline=offline)
    before = reflog_snapshot(repo, upstream, offline=offline)
    status, output, stderr = repo.git.merge_base(
        "--fork-point",
        "--end-of-options",
        upstream,
        head,
        with_extended_output=True,
        with_exceptions=False,
        env=OFFLINE_GIT_ENV if offline else None,
    )
    _refuse_if_shallow(repo, question, offline=offline)
    if reflog_snapshot(repo, upstream, offline=offline) != before:
        message = f"reflog of {upstream} changed during fork-point collection"
        raise WheresatGraphError(message)
    if status not in {GIT_ANSWERED_YES, GIT_ANSWERED_NO}:
        reported = failure_line(stderr, status)
        msg = f"cannot find the fork point of {head} and {upstream}: {reported}"
        raise WheresatGraphError(msg)
    if status == GIT_ANSWERED_NO or not before:
        return None
    return str(output).strip()


def reflog_snapshot(repo: Repo, upstream: str, *, offline: bool) -> str:
    """Return an opaque reflog observation for consistency comparisons.

    Parameters
    ----------
    repo : Repo
        Repository containing the reflog.
    upstream : str
        Ref whose commits, selectors and messages are observed.
    offline : bool
        Whether lazy fetching must be disabled.

    Returns
    -------
    str
        Snapshot compared only for equality, empty when the reflog is absent.

    Raises
    ------
    WheresatGraphError
        If Git cannot read the reflog.

    """
    try:
        return str(
            repo.git.reflog(
                "show",
                "--format=%H %gD %gs",
                "--date=raw",
                "--end-of-options",
                upstream,
                env=OFFLINE_GIT_ENV if offline else None,
            )
        )
    except GitCommandError as exc:
        message = f"cannot snapshot the reflog of {upstream}: {exc}"
        raise WheresatGraphError(message) from exc


def _refuse_if_shallow(repo: Repo, question: str, *, offline: bool) -> None:
    """Refuse a traversal when Git reports a shallow graft."""
    if is_shallow(repo, offline=offline):
        message = f"{question}: {shallow_refusal()}"
        raise ShallowHistoryError(message)
