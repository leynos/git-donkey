"""The repository's checkout state and configured remotes, read-only.

Resolution asks two questions of the checkout itself before any history is
examined: which branch its ``HEAD`` has checked out, when ``--branch`` named
none, and which remotes its configuration names, when ``--onto`` named none.
Both are facts about the checkout rather than about the commit graph, so they
live in their own read-only port beside :mod:`git_donkey.wheresat_graph`
instead of widening the history port. Nothing here can write, and no read
leaves the local repository: ``HEAD`` and the remote entries are local state.

"""

from __future__ import annotations

import configparser
import dataclasses
import typing as typ

from git_donkey.wheresat_errors import WheresatConfigurationError

if typ.TYPE_CHECKING:
    from git import Repo


@dataclasses.dataclass(frozen=True, slots=True)
class GitWheresatCheckout:
    """Git-backed reads of the checkout's ``HEAD`` and configured remotes.

    Parameters
    ----------
    repo : git.Repo
        Repository to read. This class never writes to it.

    """

    repo: Repo

    def checked_out_branch(self) -> str | None:
        """Return the branch ``HEAD`` names, or ``None`` when detached.

        Returns
        -------
        str | None
            The checked-out branch's short name, or ``None`` when ``HEAD`` is
            detached and so names no branch.

        """
        if self.repo.head.is_detached:
            return None
        return self.repo.active_branch.name

    def configured_remotes(self) -> tuple[str, ...]:
        """Return configured remote names in configuration order.

        Returns
        -------
        tuple[str, ...]
            One name per configured remote, in the order Git's configuration
            lists them, so the first is the principal remote.

        Raises
        ------
        WheresatConfigurationError
            If the repository configuration cannot be read or parsed.

        """
        try:
            return tuple(remote.name for remote in self.repo.remotes)
        except configparser.Error as exc:
            msg = f"the repository configuration could not be read: {exc}"
            raise WheresatConfigurationError(msg) from exc
