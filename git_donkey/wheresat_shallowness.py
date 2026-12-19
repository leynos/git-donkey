"""Whether a repository's history is shallow, asked at the read that needs it.

A shallow repository is one Git's traversal stops short in: a graft records
where the clone was cut, and every question about ancestry or range answers
from the commits on this side of it. :mod:`git_donkey.wheresat_graph` refuses
the history questions that a graft would answer wrongly, and this is the read
that decides when to.

It is kept apart from that module because the question is about the
repository's state rather than about a commit, and because it is the one read
whose answer may change under the port: the port writes nothing, but a
depth-limited fetch or a clone finishing beside it can make the repository
shallow between two reads. The answer is therefore never remembered, which is
easier to see — and to test — when the read stands on its own.

Nothing here can write. ``git rev-parse --is-shallow-repository`` reads the
graft file and prints whether one is in effect.

"""

from __future__ import annotations

import typing as typ

from git import GitCommandError, Repo

from git_donkey._constants import OFFLINE_GIT_ENV
from git_donkey.wheresat_errors import WheresatGraphError
from git_donkey.wheresat_git_failures import failure_line

_SHALLOW_REFUSAL: typ.Final = (
    "the repository's history is shallow, so Git's traversal stops at the "
    "graft: deepen the clone and retry"
)
"""Why a history question is refused in a shallow repository."""


def is_shallow(repo: Repo, *, offline: bool = False) -> bool:
    """Return whether a graft cuts Git's traversal short.

    The question is asked afresh at every call rather than remembered from the
    first. The caller writes nothing, but the repository is shared: another
    process can make it shallow between two reads, and a remembered ``False``
    would then let a listing that stops at the new graft report itself as the
    whole history. The command reads one file, so asking it per read costs
    little against the truncation it protects.

    Parameters
    ----------
    repo : Repo
        Repository whose graft is read.
    offline : bool, optional
        Whether Git must refuse a lazy fetch from a promisor remote.

    Returns
    -------
    bool
        Whether a graft cuts Git's traversal short.

    Raises
    ------
    WheresatGraphError
        If Git cannot say whether the history is shallow.

    """
    try:
        answer = repo.git.rev_parse(
            "--is-shallow-repository",
            env=OFFLINE_GIT_ENV if offline else None,
        )
    except GitCommandError as exc:
        reported = failure_line(exc.stderr, exc.status)
        msg = f"cannot tell whether the history is shallow: {reported}"
        raise WheresatGraphError(msg) from exc
    return str(answer).strip() == "true"


def shallow_refusal() -> str:
    """Return why a question is refused in a shallow repository.

    Returns
    -------
    str
        The refusal's wording, which every caller quotes so one clone that
        needs deepening is described the same way whichever read met it.

    """
    return _SHALLOW_REFUSAL
