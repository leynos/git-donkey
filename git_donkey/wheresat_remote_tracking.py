"""Resolve the remote-tracking ref a branch could be known by.

A branch reaches the remote's copy of itself through a ref the last fetch left
behind, and that ref's name is not the branch's: the branch is
``refs/heads/<branch>`` while the ref that tracks its remote is
``refs/remotes/<remote>/<branch>``. This adapter-owned reader is the one place
that enumerates the names by which a branch could be known and answers the
first that resolves to a commit, so no domain module needs to know a ref prefix.

"""

from __future__ import annotations

import typing as typ

from git_donkey import stack_record_git
from git_donkey._constants import GIT_ANSWERED_NO, GIT_ANSWERED_YES, OFFLINE_GIT_ENV
from git_donkey.wheresat_errors import WheresatGraphError
from git_donkey.wheresat_git_failures import failure_line

if typ.TYPE_CHECKING:
    from git import Repo


def remote_tracking_ref(
    repo: Repo, branch: str, *, offline: bool = False
) -> str | None:
    """Return the remote-tracking ref a branch names, or ``None`` when none does.

    Every name the branch could be known by is tried and the first that
    resolves to a commit is the answer: the name itself when it is already a
    full ref path, because a record that kept one names its own ref;
    ``refs/remotes/<branch>``, the short form a record may have written; and
    ``refs/remotes/<remote>/<branch>`` for each remote the repository
    configures, in Git's own configuration order.

    Parameters
    ----------
    repo : Repo
        Repository whose refs are read.
    branch : str
        Branch name, or the full ref path a record wrote in its place.
    offline : bool, optional
        Whether every Git read must refuse a lazy fetch from a promisor remote.

    Returns
    -------
    str | None
        The first candidate that resolves to a commit, as the ref *name* and
        never the object ID it names. ``None`` says no candidate names a
        commit, which is an answer and not a fault.

    Raises
    ------
    WheresatGraphError
        If Git cannot put the question about one of the candidates.

    """
    env = OFFLINE_GIT_ENV if offline else None
    for candidate in _candidates(repo, branch):
        status, _, stderr = repo.git.rev_parse(
            "--verify",
            "--quiet",
            "--end-of-options",
            f"{candidate}^{{commit}}",
            with_extended_output=True,
            with_exceptions=False,
            env=env,
        )
        if status == GIT_ANSWERED_YES:
            return candidate
        if status != GIT_ANSWERED_NO:
            reported = failure_line(stderr, status)
            msg = f"cannot tell whether {candidate!r} is a ref: {reported}"
            raise WheresatGraphError(msg)
        if _ref_exists(repo, candidate, env=env):
            msg = (
                f"cannot read {candidate!r} as a commit: the ref names a commit "
                "this repository does not have"
            )
            raise WheresatGraphError(msg)
    return None


def _ref_exists(repo: Repo, candidate: str, *, env: dict[str, str] | None) -> bool:
    """Return whether the ref itself exists, even if its commit is missing.

    ``rev-parse`` with ``^{commit}`` answers status 1 for both an absent ref and
    a ref pointing at an object the repository lacks. Asking again without the
    peel distinguishes them: a ref that exists prints its object ID and exits
    zero even when that object is missing.

    Returns
    -------
    bool
        Whether the ref itself exists.

    Raises
    ------
    WheresatGraphError
        If Git cannot put the question about the candidate ref.

    """
    status, _, stderr = repo.git.rev_parse(
        "--verify",
        "--quiet",
        "--end-of-options",
        candidate,
        with_extended_output=True,
        with_exceptions=False,
        env=env,
    )
    if status == GIT_ANSWERED_YES:
        return True
    if status == GIT_ANSWERED_NO:
        return False
    reported = failure_line(stderr, status)
    msg = f"cannot tell whether {candidate!r} is a ref: {reported}"
    raise WheresatGraphError(msg)


def _candidates(repo: Repo, branch: str) -> tuple[str, ...]:
    """Return the ref names ``branch`` could be known by, in the order tried."""
    # A full ref path is a ref in its own right: appending it to a remote
    # prefix would ask about a different, invented ref such as
    # ``refs/remotes/origin/refs/heads/topic``. A bare name is not asked as
    # itself because Git resolves that against ``refs/heads``, not remotes.
    if branch.startswith("refs/"):
        return (branch,)
    candidates = [f"{stack_record_git.REMOTE_TRACKING_PREFIX}{branch}"]
    candidates.extend(
        f"{stack_record_git.REMOTE_TRACKING_PREFIX}{remote.name}/{branch}"
        for remote in repo.remotes
    )
    return tuple(candidates)
