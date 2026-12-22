"""The pure ports a ``git wheresat`` run reads and asks through.

A port is the vocabulary a domain module is written in, so it lives in a pure
module that reaches no Git, filesystem, socket, or observability layer. The
concrete adapters stay in their own modules: :mod:`git_donkey.wheresat_graph`
implements :class:`WheresatGraph`, :mod:`git_donkey.wheresat_checkout`
implements :class:`WheresatCheckout`, and :mod:`git_donkey.wheresat_github`
implements :class:`WheresatGitHub`. A decision module imports this module and
cannot reach an adapter through the type it was handed.

The value types a port exchanges stay with the modules that own them — the
history answers in :mod:`git_donkey.wheresat_records` and the pull request
identity in :mod:`git_donkey.stack_records` — so this module holds only the
surfaces and the association page, which is the one value whose shape is the
forge question itself.
"""

from __future__ import annotations

import dataclasses
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey import stack_records
    from git_donkey.stack_record_ports import RefName
    from git_donkey.wheresat_records import (
        Ancestry,
        ParentPullRequest,
        PathChange,
        WorktreeState,
    )


@dataclasses.dataclass(frozen=True, slots=True)
class AssociationPage:
    """Pull requests associated with a bounded set of commits.

    ``associations`` holds one entry per commit that was examined, including an
    empty tuple for a commit GitHub associates with nothing: the two are
    different answers, and a mapping that simply omitted the second would let a
    truncated search and a barren one look alike.

    Parameters
    ----------
    associations : collections.abc.Mapping[str, tuple[PullRequestIdentity, ...]]
        Pull requests GitHub associates with each examined commit.
    commits_examined : int
        How many commits were actually asked about.
    truncated : bool
        Whether commits were left unexamined, by the limit or by the budget.

    """

    associations: cabc.Mapping[str, tuple[stack_records.PullRequestIdentity, ...]]
    commits_examined: int
    truncated: bool


@dataclasses.dataclass(frozen=True, slots=True)
class PullRequestHeadFetch:
    """What fetching a pull request's head from one remote produced.

    Parameters
    ----------
    commit : str | None
        The head commit fetched from the first source that supplied one, or
        ``None`` when no source supplied a commit.
    failures : tuple[str, ...]
        Each refusal or mismatch encountered while trying the sources, in the
        order they were tried.

    """

    commit: str | None = None
    failures: tuple[str, ...] = ()


class WheresatGraph(typ.Protocol):
    """Read-only Git surface required to collect boundary evidence."""

    def resolve(self, rev: str | RefName) -> str:
        """Return the full commit object ID for a revision or ref identifier."""

    def is_ancestor(self, ancestor: str, descendant: str) -> Ancestry:
        """Answer one ancestry question, or report that Git could not."""

    def merge_bases(self, left: str, right: str) -> tuple[str, ...]:
        """Return every best common ancestor of two commits."""

    def reflog_snapshot(self, upstream_ref: RefName) -> str:
        """Return an opaque observation of the ref's reflog for equality checks.

        Parameters
        ----------
        upstream_ref : RefName
            Ref identifying the reflog to observe.

        Returns
        -------
        str
            Adapter-owned snapshot, or an empty string when the reflog is absent.

        Raises
        ------
        WheresatGraphError
            If the reflog cannot be read.

        """

    def fork_point(self, upstream_ref: RefName, head: str) -> str | None:
        """Find the fork point using a stable upstream reflog.

        Parameters
        ----------
        upstream_ref : RefName
            Ref whose reflog supplies the candidate.
        head : str
            Child commit whose fork point is sought.

        Returns
        -------
        str | None
            Fork-point commit, or ``None`` for an absent reflog or no match.

        Raises
        ------
        ShallowHistoryError
            If shallow history prevents a complete traversal.
        WheresatGraphError
            If the reflog changes, cannot be read, or Git cannot answer.

        """

    def ref_name(self, rev: str) -> RefName | None:
        """Return the ref identifier a revision names, or None when it names none."""

    def symbolic_ref(self, name: RefName) -> RefName | None:
        """Return what a symbolic ref points at, or None when it is not one."""

    def local_branch_ref(self, branch: str) -> RefName:
        """Return the opaque local branch ref identifier for a branch name."""

    def remote_head_ref(self, remote: str) -> RefName:
        """Return the opaque symbolic default-branch alias for a remote."""

    def remote_tracking_ref(self, branch: str) -> RefName | None:
        """Return the remote-tracking ref a branch names, or None when none does."""

    def history(self, rev: str, *, limit: int | None = None) -> tuple[str, ...]:
        """Return commits reachable from rev, oldest first, newest ``limit`` of them."""

    def commits_in_range(
        self, exclude: str, include: str, *, not_reachable_from: str | None = None
    ) -> tuple[str, ...]:
        """Return commits reachable from include and not from exclude."""

    def merge_commits_in_range(self, base: str, tip: str) -> tuple[str, ...]:
        """Return the merge commits reachable from tip and not base."""

    def tree_of(self, rev: str) -> str:
        """Return the tree object ID of a commit."""

    def commit_parents(self, commit: str) -> tuple[str, ...]:
        """Return a commit's header parents without traversing history."""

    def cumulative_patch_identifier(self, base: str, tip: str) -> str | None:
        """Return one stable patch identifier for the whole ``base..tip`` diff."""

    def changed_paths(self, base: str, tip: str) -> cabc.Mapping[str, PathChange]:
        """Return each changed path's state before and after ``base..tip``."""

    def is_reachable_from_durable_ref(self, commit: str) -> bool:
        """Return whether any ref outside the evidence namespace reaches it."""

    def worktree_state(self, branch: str) -> WorktreeState:
        """Return what the worktree holding ``branch`` is in the middle of."""


class WheresatCheckout(typ.Protocol):
    """Read-only surface for the checkout's branch and configured remotes."""

    def checked_out_branch(self) -> str | None:
        """Return the branch ``HEAD`` names, or ``None`` when detached."""

    def configured_remotes(self) -> tuple[str, ...]:
        """Return configured remote names in configuration order."""


class WheresatGitHub(typ.Protocol):
    """GitHub surface required to identify and describe the parent."""

    def pull_request(
        self, identity: stack_records.PullRequestIdentity
    ) -> ParentPullRequest:
        """Return merge state, head, base, integration commit, and stack flag."""

    def pull_request_body(self, identity: stack_records.PullRequestIdentity) -> str:
        """Return a pull request body, for shared-record extraction."""

    def stack_parent(
        self, identity: stack_records.PullRequestIdentity
    ) -> stack_records.PullRequestIdentity | None:
        """Return the pull request below this one in a native GitHub stack."""

    def associated_pull_requests(
        self,
        repository: str,
        commits: cabc.Sequence[str],
        *,
        limit: int,
    ) -> AssociationPage:
        """Return the pull requests associated with a bounded set of commits."""


class WheresatRefReader(typ.Protocol):
    """The read-only cache surface ``git wheresat`` reaches through a port."""

    def cached_pull_request_head(self, parent: ParentPullRequest) -> str | None:
        """Return the cached head commit for ``parent``, or None when uncached.

        Raises
        ------
        WheresatRefError
            If the parent's head cannot be cached because its cache ref cannot
            be named.

        """


class WheresatRefWriter(typ.Protocol):
    """The ref-writing surface ``git wheresat`` reaches through a port.

    The methods speak in domain terms: a parent pull request, a branch, and a
    commit. How those map to cache refs, source refspecs, and durable refs is
    the adapter's business, so the use cases that call them never hold Git ref
    spelling. Cache reads live on :class:`WheresatRefReader`, so a use case
    can ask the cache a question without holding write capability.
    """

    def fetch_pull_request_head(
        self, remote: str, parent: ParentPullRequest
    ) -> PullRequestHeadFetch:
        """Fetch ``parent``'s head from ``remote`` into the durable cache ref.

        The adapter tries the pull request's own ref and then its head branch,
        holding each result to the head the payload reports. It returns the
        commit it found and the failures it collected, without raising for a
        source that refused; the use case decides what no head or another head
        means.
        """

    def retain_boundary(self, branch: str, commit: str) -> str:
        """Keep a durable ref for an otherwise unreachable boundary (INV-8)."""

    def release(self, op_id: str) -> None:
        """Delete a run's per-run namespace, and only that namespace."""
