"""GitHub as a source of parent evidence for ``git wheresat``.

The command asks the forge four questions and no more: what a pull request
merged as, what its body says, whether GitHub records it as part of a stack,
and which pull requests a bounded set of commits belongs to. They are declared
in :mod:`git_donkey.wheresat_ports` as
:class:`~git_donkey.wheresat_ports.WheresatGitHub` rather than left implicit,
so that a run can be handed a recording or a stub without the command learning
a second way to reach the network.

Every question goes through the shared transport in
:mod:`git_donkey.wheresat_github_transport`, which makes the failure
vocabulary complete: an answer that is not ``200``
becomes :class:`~git_donkey.wheresat_errors.WheresatGitHubError` there and
nowhere else, so a status this module has never seen cannot reach a caller as
though it were data. That is the INV-5 obligation at this boundary — a 404 from
a credential that cannot see a private repository is not "there is no such pull
request", and it is reported as a question GitHub could not answer rather than
as a parent that is not there.

The search for a commit's pull requests lives in
:mod:`git_donkey.wheresat_github_search` and is bounded by the caller's
domain-computed commit limit and by the transport's wall-clock budget, because
GitHub's primary limit is 5,000 requests an hour and a long child branch would
spend them one commit at a time. A search that stopped short says so in
:attr:`~git_donkey.wheresat_ports.AssociationPage.truncated` rather than
returning the part it saw as though it were the whole answer; what to do about
that — refuse, and advise the caller to name the parent — is the caller's
decision, because only the caller knows whether the user already named one.

Reading the decoded bodies those requests return belongs to
:mod:`git_donkey.wheresat_payload`, so what is left here is the adapter that
composes transport, payload decoding, the association search, and the explicit
payload cache.

Nothing here writes, and nothing here decides whether a parent is acceptable. A
pull request this module returns is what GitHub says about it, and the gates
that weigh it live above.

"""

from __future__ import annotations

import dataclasses
import time
import typing as typ

from git_donkey import stack_records
from git_donkey.stack_records import identity_text
from git_donkey.wheresat_errors import WheresatGitHubError, WheresatUsageError
from git_donkey.wheresat_github_search import search_associations
from git_donkey.wheresat_github_transport import (
    NETWORK_BUDGET_SECONDS,
    open_github_session,
    request_json,
)
from git_donkey.wheresat_payload import (
    count_field,
    flag_field,
    list_field,
    mapping,
    nested,
    pull_identity,
    sequence,
    string_field,
)
from git_donkey.wheresat_records import ParentPullRequest

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    import requests

    from git_donkey.wheresat_ports import AssociationPage

type _PayloadCache = dict[stack_records.PullRequestIdentity, cabc.Mapping[str, object]]
"""Decoded pull request payloads, keyed by the pull request they describe."""


@dataclasses.dataclass(slots=True)
class PayloadCache:
    """Explicit cache of decoded pull request payloads.

    The cache is an injected object the caller can see and replace; it exists
    only so three questions about one pull request pay for one request. A
    missing entry is distinguished from an entry holding no mapping, because
    only the first means the request must be made.
    """

    entries: _PayloadCache = dataclasses.field(default_factory=dict)

    def get(
        self, identity: stack_records.PullRequestIdentity
    ) -> cabc.Mapping[str, object] | None:
        """Return the cached payload for ``identity``, if one was read."""
        try:
            return self.entries[identity]
        except KeyError:
            return None

    def put(
        self,
        identity: stack_records.PullRequestIdentity,
        payload: cabc.Mapping[str, object],
    ) -> None:
        """Remember ``payload`` as the answer for ``identity``."""
        self.entries[identity] = payload


def open_github() -> ApiWheresatGitHub:
    """Return the GitHub adapter, drawing its credential from where one is kept.

    The credential is read from ``GITHUB_TOKEN``, then ``GH_TOKEN``, then the
    file ``git fafo`` caches, in that order. There is deliberately no fourth
    source: this command may not start an interactive authorization, because
    the run that would block on one is the run nobody can use from a script.

    Returns
    -------
    ApiWheresatGitHub
        The adapter, over an authenticated session.

    Raises
    ------
    WheresatCredentialError
        If none of the three sources holds a token.

    """
    return ApiWheresatGitHub(open_github_session())


@dataclasses.dataclass(frozen=True, slots=True)
class ApiWheresatGitHub:
    """The GitHub implementation of :class:`WheresatGitHub`.

    Parameters
    ----------
    session : requests.Session
        Transport every request goes through. It carries the credential and
        the media type; this class adds nothing to it, so a recorded session
        replays the same requests the live one would have made.
    clock : collections.abc.Callable[[], float], optional
        Monotonic clock the association search measures its budget with. It is
        a parameter because a test cannot wait a minute to watch a budget run
        out, and because nothing else here reads the time.
    cache : PayloadCache, optional
        Explicit cache of decoded pull request payloads. Three questions read
        one pull request's own payload, and the caller can supply or replace
        this cache object.

    """

    session: requests.Session
    clock: cabc.Callable[[], float] = time.monotonic
    cache: PayloadCache = dataclasses.field(default_factory=PayloadCache)

    def pull_request(
        self, identity: stack_records.PullRequestIdentity
    ) -> ParentPullRequest:
        """Return merge state, head, base, integration commit, and stack flag.

        Parameters
        ----------
        identity : stack_records.PullRequestIdentity
            Pull request to read.

        Returns
        -------
        ParentPullRequest
            What GitHub reports, with ``head_fetched_from`` left ``None``
            because no fetch has happened yet: the origin of a head is a fact
            about a fetch, and the gate that weighs it must see the absence
            rather than be told the head came from its own repository.

        """
        payload = self._payload(identity)
        merged_at = string_field(nested(payload, "merged_at")) or None
        merged = flag_field(nested(payload, "merged")) or merged_at is not None
        landed = string_field(nested(payload, "merge_commit_sha")) or None
        return ParentPullRequest(
            identity=identity,
            merged=merged,
            merged_at=merged_at,
            head_sha=string_field(nested(payload, "head", "sha")),
            head_ref=string_field(nested(payload, "head", "ref")),
            head_repository=string_field(nested(payload, "head", "repo", "full_name")),
            head_fetched_from=None,
            base_ref=string_field(nested(payload, "base", "ref")),
            base_repository=string_field(nested(payload, "base", "repo", "full_name")),
            landed=landed if merged else None,
            stacked=nested(payload, "stack") is not None,
        )

    def pull_request_body(self, identity: stack_records.PullRequestIdentity) -> str:
        """Return a pull request body, for shared-record extraction.

        Parameters
        ----------
        identity : stack_records.PullRequestIdentity
            Pull request to read.

        Returns
        -------
        str
            The body, or the empty string when GitHub reports none. A body is
            prose a user wrote, so the empty string is the whole of what an
            absent one means here.

        """
        payload = self._payload(identity)
        return string_field(nested(payload, "body"))

    def stack_parent(
        self, identity: stack_records.PullRequestIdentity
    ) -> stack_records.PullRequestIdentity | None:
        """Return the pull request below this one in a native GitHub stack.

        A pull request's own payload says which stack it belongs to and where
        it sits in it, but not which pull request is below it; that neighbour
        is named only by the stack itself. So a pull request whose ``stack`` is
        present and whose position is above the bottom costs a second request,
        and one GitHub does not record as stacked costs none.

        Parameters
        ----------
        identity : stack_records.PullRequestIdentity
            Pull request to read.

        Returns
        -------
        stack_records.PullRequestIdentity | None
            The pull request immediately below it, or ``None`` when GitHub
            records no stack for it or records it at the bottom of one.

        Raises
        ------
        WheresatGitHubError
            If the stack's listing does not place this pull request uniquely at
            the position its payload reports, or lists a pull request below it
            that names no number.

        """
        payload = self._payload(identity)
        position = count_field(nested(payload, "stack", "position"))
        if position is None or position <= 1:
            return None
        neighbours = self._stack_members(identity)
        listed = _listed_position(identity, neighbours, position)
        return _predecessor(identity, neighbours[listed - 2], listed)

    def associated_pull_requests(
        self,
        repository: str,
        commits: cabc.Sequence[str],
        *,
        limit: int,
    ) -> AssociationPage:
        """Return the pull requests associated with a bounded set of commits.

        At most ``limit`` commits are asked about, and at most
        :data:`NETWORK_BUDGET_SECONDS` of wall clock is spent asking.

        Parameters
        ----------
        repository : str
            ``OWNER/REPOSITORY`` slug the commits belong to.
        commits : collections.abc.Sequence[str]
            Commits to ask about, in the order the run would rather know.
        limit : int
            Most commits the caller permits the search to examine.

        Returns
        -------
        AssociationPage
            One entry per commit examined, and whether commits were left over.

        """
        examined = commits[:limit]
        page = search_associations(
            self,
            repository,
            examined,
            deadline=self.clock() + NETWORK_BUDGET_SECONDS,
        )
        return dataclasses.replace(
            page, truncated=page.truncated or len(examined) < len(commits)
        )

    def get(self, *parts: str, params: cabc.Mapping[str, str] | None = None) -> object:
        """Return what GitHub answers for one path, or raise for anything else.

        Parameters
        ----------
        *parts : str
            Path below the API root, unencoded and unjoined.
        params : collections.abc.Mapping[str, str] | None, optional
            Query parameters, when the endpoint takes any.

        Returns
        -------
        object
            The decoded body, whose shape is the endpoint's business and not
            this method's.

        Raises
        ------
        WheresatUsageError
            If a component is ``.`` or ``..``, which names a step of the path
            rather than a resource at it.
        WheresatGitHubError
            If the request did not produce a ``200`` with a JSON body, which
            is every way a question can go unanswered: a status GitHub chose,
            a connection that never completed, and a name that would not
            resolve.

        """
        return request_json(self.session, *parts, params=params)

    def _payload(
        self, identity: stack_records.PullRequestIdentity
    ) -> cabc.Mapping[str, object]:
        """Return the pull request's own payload, asking GitHub at most once.

        Three questions read one pull request from one endpoint — whether it
        merged, what its body says, and where it sits in a stack — and a run
        that asks all three would otherwise read the same resource three times.
        The first ask is kept in :attr:`cache`, which the caller can supply or
        replace.

        Parameters
        ----------
        identity : stack_records.PullRequestIdentity
            Pull request whose payload is wanted.

        Returns
        -------
        collections.abc.Mapping[str, object]
            The decoded payload, whose fields are the callers' business.

        Raises
        ------
        WheresatGitHubError
            If the request did not produce a ``200`` with a JSON object body.

        """
        cached = self.cache.get(identity)
        if cached is not None:
            return cached
        payload = mapping(self.get(*_pull_path(identity)))
        self.cache.put(identity, payload)
        return payload

    def _stack_members(
        self, identity: stack_records.PullRequestIdentity
    ) -> tuple[cabc.Mapping[str, object], ...]:
        """Return the pull requests of the stack that holds ``identity``.

        The endpoint is asked for the stack containing one pull request rather
        than for the repository's stacks, because that is the question this
        method has: the answer is either one stack or none.

        Every member is read as an object, and one that cannot be is refused.
        :meth:`stack_parent` finds a pull request's neighbour by its position
        in this tuple, so a member quietly dropped would shift every index
        above it and name a different pull request — or the pull request
        itself — rather than reporting that the stack could not be read.

        Returns
        -------
        tuple[collections.abc.Mapping[str, object], ...]
            The stack's pull requests, in GitHub's order, which is the bottom
            of the stack first.

        Raises
        ------
        WheresatGitHubError
            If the stack lists a member this version cannot read.

        """
        owner, name = _slug(identity.repository)
        params = {"pull_request": str(identity.number)}
        payload = self.get("repos", owner, name, "stacks", params=params)
        stacks = sequence(payload, "a list of stacks")
        if not stacks:
            return ()
        members = list_field(nested(stacks[0], "pull_requests"))
        return tuple(mapping(member) for member in members)


def _listed_position(
    identity: stack_records.PullRequestIdentity,
    members: cabc.Sequence[cabc.Mapping[str, object]],
    position: int,
) -> int:
    """Return the child's 1-based position, refusing a shifted or absent listing."""
    found = [
        index
        for index, member in enumerate(members, start=1)
        if pull_identity(identity.repository, member) == identity
    ]
    if not found:
        msg = (
            f"GitHub reports {identity_text(identity)} at position {position} "
            "of a stack that does not list it, so the stack changed while it "
            "was read"
        )
        raise WheresatGitHubError(msg)
    if len(found) > 1:
        msg = (
            f"GitHub's stack for {identity_text(identity)} lists it at more "
            "than one position, so the stack changed while it was read"
        )
        raise WheresatGitHubError(msg)
    listed = found[0]
    if listed != position:
        msg = (
            f"GitHub reports {identity_text(identity)} at position {position}, "
            f"but its stack lists it at position {listed}, so the stack changed "
            "while it was read"
        )
        raise WheresatGitHubError(msg)
    return listed


def _predecessor(
    identity: stack_records.PullRequestIdentity,
    member: cabc.Mapping[str, object],
    position: int,
) -> stack_records.PullRequestIdentity:
    """Return the pull request one below the child at ``position``, checking it.

    The child's own position in the listing has already been validated against
    its payload, so the member below it cannot be the child again. This refuses
    a member below it that names no number, because answering with nothing
    would read as the bottom of a stack and feed the gates a parent this run
    never found.

    Returns
    -------
    stack_records.PullRequestIdentity
        The pull request below ``identity``.

    Raises
    ------
    WheresatGitHubError
        If the member names no number.

    """
    below = pull_identity(identity.repository, member)
    if below is not None:
        return below
    msg = (
        f"GitHub's stack for {identity_text(identity)} lists no pull request "
        f"number at position {position - 1}, so the stack changed while it was "
        "read"
    )
    raise WheresatGitHubError(msg)


def _slug(repository: str) -> tuple[str, str]:
    """Return the owner and repository name a slug is made of.

    Parameters
    ----------
    repository : str
        ``OWNER/REPOSITORY`` slug to split.

    Returns
    -------
    tuple[str, str]
        The slug's two components.

    Raises
    ------
    WheresatUsageError
        If the value is not an ``OWNER/REPOSITORY`` slug. Every identity
        reaching here is parsed from a command line or a record, both of which
        validate it, so what is left for this to refuse is a value that is not
        a slug at all. The two components are returned unescaped: ``.`` and
        ``..`` among them are refused, and every other character that could
        end a path or open a query is encoded, where the API path is joined
        from them.

    """
    owner, separator, name = repository.partition("/")
    if not stack_records.is_repository_slug(owner, separator, name):
        msg = f"{repository!r} is not an OWNER/REPOSITORY slug"
        raise WheresatUsageError(msg)
    return owner, name


def _pull_path(identity: stack_records.PullRequestIdentity) -> tuple[str, ...]:
    """Return the API path of one pull request."""
    owner, name = _slug(identity.repository)
    return "repos", owner, name, "pulls", str(identity.number)
