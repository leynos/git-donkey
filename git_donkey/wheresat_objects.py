"""Raw Git object reads the read-only port delegates to.

``git wheresat`` asks two questions about an object rather than about a range:
which tree a revision names, and which parents a commit's own header records.
They live here rather than in :mod:`git_donkey.wheresat_graph` because the
graph module sits close to the house line limit and its subject is the port's
history questions; the object reads share the offline transport guard and the
failure vocabulary, and nothing here writes.
"""

from __future__ import annotations

import typing as typ

from git import GitCommandError

from git_donkey._constants import OFFLINE_GIT_ENV
from git_donkey.wheresat_errors import WheresatGraphError
from git_donkey.wheresat_git_failures import failure_line

if typ.TYPE_CHECKING:
    from git import Repo


def tree_of(repo: Repo, rev: str, *, offline: bool = False) -> str:
    """Return the tree object ID a revision names.

    Parameters
    ----------
    repo : Repo
        Repository to read.
    rev : str
        Revision whose tree is wanted.
    offline : bool, optional
        Whether Git must refuse a lazy fetch from a promisor remote.

    Returns
    -------
    str
        The forty-character object ID of the commit's tree.

    Raises
    ------
    WheresatGraphError
        If Git cannot resolve ``rev`` to a tree.

    """
    try:
        value = repo.git.rev_parse(
            "--verify",
            "--end-of-options",
            f"{rev}^{{tree}}",
            env=OFFLINE_GIT_ENV if offline else None,
        )
    except GitCommandError as exc:
        reported = failure_line(exc.stderr, exc.status)
        msg = f"cannot read the tree of {rev!r}: {reported}"
        raise WheresatGraphError(msg) from exc
    return str(value).strip()


def commit_parents(
    repo: Repo, commit: str, *, offline: bool = False
) -> tuple[str, ...]:
    """Return the parent object IDs recorded in ``commit``'s own header.

    The commit object is read directly rather than through a traversal: a
    shallow graft hides a parent from ``rev-list --parents`` and a missing
    parent object makes the traversal fail before it can report the header,
    while the commit's own ``parent`` lines still say whether it is a root.

    Parameters
    ----------
    repo : Repo
        Repository to read.
    commit : str
        Commit whose parent metadata is read.
    offline : bool, optional
        Whether Git must refuse a lazy fetch from a promisor remote.

    Returns
    -------
    tuple[str, ...]
        The parent object IDs in header order; empty for a root commit.

    Raises
    ------
    WheresatGraphError
        If the commit object cannot be read.

    """
    try:
        raw = repo.git.cat_file(
            "commit",
            commit,
            env=OFFLINE_GIT_ENV if offline else None,
        )
    except GitCommandError as exc:
        reported = failure_line(exc.stderr, exc.status)
        msg = f"cannot read the parents of {commit!r}: {reported}"
        raise WheresatGraphError(msg) from exc
    parents: list[str] = []
    for line in str(raw).splitlines():
        if not line:
            break
        if line.startswith("parent "):
            parents.append(line.removeprefix("parent ").strip())
    return tuple(parents)
