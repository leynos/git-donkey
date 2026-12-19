"""Which commits in a replay range are merges, and why the report cares.

``git rebase`` drops merge commits under its default settings: a merge records
a resolution that exists on neither of its parents, and replaying the range
commit by commit cannot reproduce it. So a range holding a merge cannot be
replayed by the ``git rebase --onto`` the report prints — the resolution the
merge carried would be lost — and the report reads this before offering an
executable plan.

The read is here rather than in the port's own module because it shares the
port's shallow-history rule and nothing else: a listing that stopped at a graft
is not a whole listing, so the question is refused where the range's contents
are. See :mod:`git_donkey.wheresat_shallowness` for the shallow check it uses.

"""

from __future__ import annotations

import typing as typ

from git_donkey._constants import GIT_ANSWERED_YES, OFFLINE_GIT_ENV
from git_donkey.wheresat_errors import ShallowHistoryError, WheresatGraphError
from git_donkey.wheresat_git_failures import failure_line
from git_donkey.wheresat_shallowness import is_shallow, shallow_refusal

if typ.TYPE_CHECKING:
    from git import Repo


def merge_commits_in_range(
    repo: Repo,
    base: str,
    tip: str,
    *,
    offline: bool = False,
) -> tuple[str, ...]:
    """Return the merge commits in ``base..tip``, oldest first.

    A merge has more than one parent, and ``git rebase`` drops merges under its
    default settings: a range holding one cannot be replayed by the
    ``git rebase --onto`` the report prints, because the resolution the merge
    carried exists on neither parent and would be lost.

    Parameters
    ----------
    repo : Repo
        Repository the range is read in.
    base : str
        Commit the range excludes.
    tip : str
        Commit the range ends at.
    offline : bool, optional
        Whether Git must refuse a lazy fetch from a promisor remote.

    Returns
    -------
    tuple[str, ...]
        The commits reachable from ``tip`` and not from ``base`` that have more
        than one parent, oldest first.

    Raises
    ------
    ShallowHistoryError
        If the repository's history is shallow, where a truncated listing would
        read as a whole one.
    WheresatGraphError
        If Git cannot list the range.

    """
    question = f"cannot trust the merges {base}..{tip}"
    if is_shallow(repo, offline=offline):
        msg = f"{question}: {shallow_refusal()}"
        raise ShallowHistoryError(msg)
    status, output, stderr = repo.git.rev_list(
        "--reverse",
        "--min-parents=2",
        "--end-of-options",
        f"{base}..{tip}",
        with_extended_output=True,
        with_exceptions=False,
        env=OFFLINE_GIT_ENV if offline else None,
    )
    if is_shallow(repo, offline=offline):
        msg = f"{question}: {shallow_refusal()}"
        raise ShallowHistoryError(msg)
    if status != GIT_ANSWERED_YES:
        reported = failure_line(stderr, status)
        msg = f"cannot list the merges {base}..{tip}: {reported}"
        raise WheresatGraphError(msg)
    return tuple(str(output).split())
