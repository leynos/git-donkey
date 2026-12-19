"""The command-line environment the ``git wheresat`` orchestration opens.

Repository discovery and forge opener selection live here rather than in the
orchestrator, so the orchestration module speaks only in resolved ports and
values, and the environment decisions are exercised at one edge.
"""

from __future__ import annotations

import typing as typ
from pathlib import Path

from git import InvalidGitRepositoryError, NoSuchPathError, Repo

from git_donkey import wheresat_github
from git_donkey.wheresat_errors import WheresatUsageError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey.wheresat_ports import WheresatGitHub


def open_repository() -> Repo:
    """Return the repository rooted at the current directory.

    Returns
    -------
    git.Repo
        Repository the run reads, found by searching upwards from the current
        directory.

    Raises
    ------
    WheresatUsageError
        If the current directory is not inside a Git repository.

    """
    try:
        return Repo(Path.cwd(), search_parent_directories=True)
    except (InvalidGitRepositoryError, NoSuchPathError) as exc:
        msg = "not inside a Git repository"
        raise WheresatUsageError(msg) from exc


def forge_opener(
    github: WheresatGitHub | None,
    *,
    offline: bool,
) -> cabc.Callable[[], WheresatGitHub] | None:
    """Return what opens the forge, or nothing when this run may not ask one.

    An offline run is offered no opener at all rather than one it declines to
    call, which is what makes ``--offline`` a property of the run instead of a
    promise the ladder's first rung happens to keep.

    Parameters
    ----------
    github : WheresatGitHub | None
        Port the caller supplied, if it supplied one.
    offline : bool
        Whether the run was told to touch nothing outside the repository.

    Returns
    -------
    collections.abc.Callable[[], WheresatGitHub] | None
        What the ladder calls when it is going to ask the forge something, or
        ``None`` when this run asks nothing.

    """
    if offline:
        return None
    if github is not None:
        return lambda: github
    return wheresat_github.open_github
