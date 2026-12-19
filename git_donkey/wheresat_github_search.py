"""The commit-to-pull-request association search for the GitHub adapter.

The adapter passes the commit sequence already bounded by the domain's search
limit and a deadline set from :data:`NETWORK_BUDGET_SECONDS`; the search stops
when that deadline passes. A search that stops short says so in
:attr:`AssociationPage.truncated` rather than returning the part it saw as the
whole answer; what to do about that belongs to the domain.
"""

from __future__ import annotations

import typing as typ

from git_donkey import stack_records
from git_donkey.wheresat_errors import WheresatUsageError
from git_donkey.wheresat_payload import associated
from git_donkey.wheresat_ports import AssociationPage

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_ASSOCIATION_PAGE_SIZE: typ.Final = 100
"""How many associations one page of the commit-pulls endpoint is asked for.

GitHub answers 30 by default, which silently drops the rest of a commit's
associations while the page still reads as complete. Asking for the maximum
makes that truncation rarer, and a page that comes back full is reported as
truncated, because a further page may exist.
"""


class AssociationSource(typ.Protocol):
    """The transport surface the association search asks through."""

    def get(self, *parts: str, params: cabc.Mapping[str, str] | None = None) -> object:
        """Return one decoded GitHub answer for an API path."""

    def clock(self) -> float:
        """Return the monotonic clock used to bound the search."""


def search_associations(
    source: AssociationSource,
    repository: str,
    commits: cabc.Sequence[str],
    *,
    deadline: float,
) -> AssociationPage:
    """Return the pull requests associated with an already-bounded commit set."""
    associations: dict[str, tuple[stack_records.PullRequestIdentity, ...]] = {}
    truncated = False
    for commit in commits:
        if source.clock() > deadline:
            truncated = True
            break
        payload = source.get(
            *_commit_pulls_path(repository, commit),
            params={"per_page": str(_ASSOCIATION_PAGE_SIZE)},
        )
        found = associated(payload, repository)
        if len(found) >= _ASSOCIATION_PAGE_SIZE:
            truncated = True
        associations[commit] = found
    return AssociationPage(
        associations=associations,
        commits_examined=len(associations),
        truncated=truncated,
    )


def _slug(repository: str) -> tuple[str, str]:
    """Return the owner and repository name a slug is made of."""
    owner, separator, name = repository.partition("/")
    if not stack_records.is_repository_slug(owner, separator, name):
        msg = f"{repository!r} is not an OWNER/REPOSITORY slug"
        raise WheresatUsageError(msg)
    return owner, name


def _commit_pulls_path(repository: str, commit: str) -> tuple[str, ...]:
    """Return the API path of the pull requests associated with one commit."""
    owner, name = _slug(repository)
    return "repos", owner, name, "commits", commit, "pulls"
