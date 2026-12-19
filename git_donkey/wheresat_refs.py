"""The evidence ref adapters: read-only cache queries and guarded writes.

``GitWheresatRefReader`` answers durable cache questions without offering any
write. ``GitWheresatRefWriter`` adds fetching and retention, and a run
constructs that writer only when it has to write, so the default path holds
nothing that could change the repository (INV-1). A run that does construct a
writer reaches only three ref namespaces:

- ``refs/wheresat/op/<op-id>/`` is where a transported boundary's evidence
  would be fetched to, one namespace per run.
  :meth:`WheresatRefWriter.release` deletes that namespace and nothing else.
  No console run creates one today: the one fetch this command performs writes
  the durable cache ref below, so the namespace is the surface a run that
  transported a boundary into it would use, and the durability suite is what
  exercises it. The namespace is never swept wholesale: refs live in the common
  ref store, so every worktree of a checkout shares ``refs/wheresat/``, and a
  blanket delete would take a sibling worktree's in-flight evidence with it.
- ``refs/wheresat/parent-head/<owner>/<repository>/<number>`` caches a fetched
  pull request head, so a second run on the same pull request performs no
  fetch at all.
- ``refs/wheresat/boundary/<branch>`` is retained only for a boundary that is
  otherwise reachable from the per-run refs alone, which is what keeps a
  reported boundary alive across ``git gc --prune=now`` (INV-8).

Every value that reaches a ref path is validated first. A branch name and both
components of a repository slug pass through
:func:`git_donkey.stack_record_git.validate_ref_component`. An operation id
must satisfy both :func:`git_donkey.wheresat_records.validate_op_id`'s alphabet
and Git's ref rules, as :func:`validate_operation_id` applies them: an id that
nested a namespace inside another run's would be deleted mid-fetch when the
outer run released its own.

See ``docs/execplans/git-wheresat-sub-command.md`` for the idempotence and
recovery rules these namespaces implement.

"""

from __future__ import annotations

import contextlib
import dataclasses
import typing as typ

from git_donkey import stack_record_git, stack_records, wheresat_records
from git_donkey._constants import (
    GIT_ANSWERED_YES,
    REF_NAME_FORMAT,
    WHERESAT_OPERATION_NAMESPACE,
)
from git_donkey.wheresat_errors import WheresatRefError
from git_donkey.wheresat_git_failures import failure_line
from git_donkey.wheresat_ports import PullRequestHeadFetch

if typ.TYPE_CHECKING:
    from git import Repo

    from git_donkey.wheresat_records import ParentPullRequest

_CACHE_NAMESPACE: typ.Final = "refs/wheresat/parent-head"
"""Durable refs caching a fetched pull request head, one per pull request."""

BOUNDARY_NAMESPACE: typ.Final = "refs/wheresat/boundary"
"""Durable refs retaining a boundary no other ref would outlive.

Public because it is an interface rather than a detail: the manual names the
namespace a retained boundary is kept under, and anything checking which refs a
run wrote has to name it too.
"""

_SLUG_COMPONENTS: typ.Final = 2
"""Number of components an ``owner/name`` repository slug is made of."""

_EVIDENCE_FETCH_ENV: typ.Final[dict[str, str]] = {"GIT_TERMINAL_PROMPT": "0"}
"""Environment additions every evidence fetch runs with.

A credential helper or ``GIT_ASKPASS`` may answer a fetch, but Git must never
stop and read a terminal prompt from a scripted run. The adapter adds this to
the inherited environment rather than replacing it, so configured helpers keep
working.
"""


EvidenceRef = typ.NewType("EvidenceRef", str)
"""A ref of the evidence namespaces, built only by the factories below."""


def per_run_ref(op_id: str, name: str) -> EvidenceRef:
    """Return ``refs/wheresat/op/<op-id>/<name>``.

    The destination a transported boundary would be fetched into. No console
    run reaches this: the fetch this command performs caches the pull request
    head under :func:`parent_head_ref`, so the per-run namespace stays the
    surface a run that transported a boundary would use, and the durability
    suite is what exercises it.

    Parameters
    ----------
    op_id : str
        Name of the namespace a transported boundary would be fetched into,
        from ``--op-id`` or a generated identifier.
    name : str
        Name of the ref within that namespace, such as ``parent-head``.

    Returns
    -------
    EvidenceRef
        The ref, safe to use as a fetch refspec destination.

    Raises
    ------
    ValueError
        If either component would be unsafe in a ref path, or if ``op_id``
        would nest one run's namespace inside another's.

    """
    return EvidenceRef(
        f"{_per_run_namespace(op_id)}/{stack_record_git.validate_ref_component(name)}"
    )


def parent_head_ref(identity: stack_records.PullRequestIdentity) -> EvidenceRef:
    """Return the durable cache ref for a pull request head.

    Parameters
    ----------
    identity : stack_records.PullRequestIdentity
        Pull request whose head the ref caches. The number is an ``int`` and
        so cannot carry a refspec separator; only the slug's two components
        need validating.

    Returns
    -------
    EvidenceRef
        ``refs/wheresat/parent-head/<owner>/<repository>/<number>``.

    Raises
    ------
    ValueError
        If the repository is not a two-component ``owner/name`` slug, or
        either of its components would be unsafe in a ref path.

    """
    owner, name = _slug_parts(identity.repository)
    return EvidenceRef(f"{_CACHE_NAMESPACE}/{owner}/{name}/{identity.number}")


def validate_operation_id(op_id: str) -> str:
    """Return an operation id that satisfies the pure and Git rules.

    Parameters
    ----------
    op_id : str
        Operation id or generated identifier.

    Returns
    -------
    str
        The id, unchanged.

    Raises
    ------
    ValueError
        If the id fails the pure alphabet rule or Git's rule for a ref path
        component.

    """
    validated = wheresat_records.validate_op_id(op_id)
    reason = stack_record_git.ref_component_rejection(validated)
    if reason is not None:
        msg = f"invalid operation id {op_id!r}: {reason}"
        raise ValueError(msg)
    return validated


def _per_run_namespace(op_id: str) -> str:
    """Return ``refs/wheresat/op/<op-id>``, refusing an op-id that nests.

    Parameters
    ----------
    op_id : str
        Name of the run's namespace.

    Returns
    -------
    str
        The namespace every ref the run creates sits under.

    Raises
    ------
    ValueError
        If ``op_id`` may not name a run's namespace, which is every way one
        could escape the namespace or nest another run inside it.

    """
    return f"{WHERESAT_OPERATION_NAMESPACE}/{validate_operation_id(op_id)}"


def _slug_parts(repository: str) -> tuple[str, str]:
    """Return the validated owner and name of an ``owner/name`` slug.

    Parameters
    ----------
    repository : str
        Fully qualified repository slug.

    Returns
    -------
    tuple[str, str]
        The owner and the repository name.

    Raises
    ------
    ValueError
        If the slug is not exactly two non-empty components, or either of
        them would be unsafe in a ref path.

    """
    parts = repository.split("/")
    if len(parts) != _SLUG_COMPONENTS or not all(parts):
        msg = f"invalid repository slug {repository!r}: expected owner/name"
        raise ValueError(msg)
    owner, name = parts
    return (
        stack_record_git.validate_ref_component(owner),
        stack_record_git.validate_ref_component(name),
    )


@dataclasses.dataclass(frozen=True, slots=True)
class GitWheresatRefReader:
    """Git-backed read-only queries of the durable cache namespace.

    Parameters
    ----------
    repo : Repo
        Repository to read cache refs from. Constructing this adapter cannot
        change the repository.

    """

    repo: Repo

    def cached_pull_request_head(self, parent: ParentPullRequest) -> str | None:
        """Return the cached head commit for ``parent``, or ``None`` when uncached.

        Parameters
        ----------
        parent : wheresat_records.ParentPullRequest
            Pull request whose head the cache ref is asked about.

        Returns
        -------
        str | None
            The commit the cache ref names, or ``None`` when it names none.

        Raises
        ------
        WheresatRefError
            If the pull request's cache ref cannot be named.

        """
        return self.commit_at(self._cache_ref(parent))

    @staticmethod
    def _cache_ref(parent: ParentPullRequest) -> EvidenceRef:
        """Return the durable cache ref for ``parent``'s head."""
        try:
            return parent_head_ref(parent.identity)
        except ValueError as exc:
            raise WheresatRefError(str(exc)) from exc

    def commit_at(self, ref: str) -> str | None:
        """Return the commit ``ref`` names, or ``None`` when it names none.

        The question is asked of the object store rather than of the ref, so a
        ref that exists but names something other than a commit answers the
        same way as a ref that is not there: neither is evidence a run may
        reason from, and the two are the same absence to a caller.

        Parameters
        ----------
        ref : str
            Ref, or any revision, to resolve.

        Returns
        -------
        str | None
            The full object ID of the commit, or ``None`` when the revision
            does not name one.

        """
        status, output, _ = self.repo.git.rev_parse(
            "--verify",
            "--quiet",
            "--end-of-options",
            f"{ref}^{{commit}}",
            with_extended_output=True,
            with_exceptions=False,
        )
        if status != GIT_ANSWERED_YES:
            return None
        return str(output).strip()


@dataclasses.dataclass(frozen=True, slots=True)
class GitWheresatRefWriter(GitWheresatRefReader):
    """Git-backed evidence fetches and boundary retainers.

    Parameters
    ----------
    repo : Repo
        Repository to write to. This is the one object in the command that
        may change a repository, and a run builds it only when it has
        something to fetch or to retain.

    """

    def fetch_pull_request_head(
        self, remote: str, parent: ParentPullRequest
    ) -> PullRequestHeadFetch:
        """Fetch ``parent``'s head from ``remote`` into the durable cache ref.

        The pull request's own ref is tried first, then its head branch, which
        is what a fork carries when it has no pull request ref of its own. Each
        result is held to the head the payload reports. A source that refuses
        or yields another commit is recorded in ``failures`` and the next
        source is tried; the first matching commit answers.

        Parameters
        ----------
        remote : str
            Remote to fetch from, by name.
        parent : wheresat_records.ParentPullRequest
            Pull request whose head is fetched.

        Returns
        -------
        PullRequestHeadFetch
            The matching commit when one was obtained, and the failures of
            every source tried before or instead.

        Raises
        ------
        WheresatRefError
            If the parent's cache ref cannot be named, which is a refusal of
            the pull request's repository rather than of a source ref.

        """
        identity = parent.identity
        destination = self._cache_ref(parent)
        source_refs = (
            f"refs/pull/{identity.number}/head",
            f"refs/heads/{parent.head_ref}",
        )
        failures: list[str] = []
        mismatched: str | None = None
        for source_ref in source_refs:
            try:
                commit = self.fetch_evidence(
                    remote, source_ref, destination, expected=parent.head_sha
                )
            except WheresatRefError as exc:
                failures.append(f"{source_ref}: {exc}")
                continue
            if commit == parent.head_sha:
                return PullRequestHeadFetch(commit=commit, failures=tuple(failures))
            mismatched = mismatched or commit
            failures.append(f"{source_ref}: fetched {commit}, not the reported head")
        return PullRequestHeadFetch(commit=mismatched, failures=tuple(failures))

    def fetch_evidence(
        self,
        remote: str,
        source_ref: str,
        destination: EvidenceRef,
        *,
        expected: str | None = None,
    ) -> str:
        """Fetch one ref into the evidence namespace, and say what it holds.

        A destination that already holds ``expected`` is left alone, which is
        what makes a second run on the same pull request perform no fetch at
        all. A destination holding any other commit is replaced only when the
        replacement fetch succeeds: the held commit is restored if the fetch
        fails, so a transient failure does not discard the cached evidence.

        Parameters
        ----------
        remote : str
            Remote to fetch from, by name.
        source_ref : str
            Ref at the remote holding the evidence, such as
            ``refs/pull/123/head``.
        destination : EvidenceRef
            Ref of this run's evidence namespace to fetch it into.
        expected : str | None, optional
            Commit the caller believes the destination already holds. When it
            holds that commit, no fetch is performed and it is returned.

        Returns
        -------
        str
            The commit the destination holds once the fetch has succeeded.

        Raises
        ------
        WheresatRefError
            If Git refuses the fetch or the deletion, or if the fetch leaves
            the destination without a commit. A failed replacement leaves the
            previously cached commit in place where the restore succeeds. The
            run has no evidence to reason from in any of those cases, and must
            not read that absence as an answer.

        """
        held = self.commit_at(destination)
        if expected is not None and held == expected:
            return expected
        if held is not None:
            self._delete_ref(destination)
        try:
            self._fetch_into_evidence_ref(remote, source_ref, destination)
        except WheresatRefError:
            self._restore_held(destination, held)
            raise
        commit = self.commit_at(destination)
        if commit is None:
            self._restore_held(destination, held)
            msg = (
                f"the fetch of {source_ref} from {remote!r} left no commit at "
                f"{destination}"
            )
            raise WheresatRefError(msg)
        return commit

    def retain_boundary(self, branch: str, commit: str) -> str:
        """Keep a durable ref for an otherwise unreachable boundary (INV-8).

        An existing ref for the branch is rewritten rather than left alone:
        the boundary a branch was cut at is that branch's answer, and a later
        run may establish a different one.

        Parameters
        ----------
        branch : str
            Branch whose boundary is being retained.
        commit : str
            Commit established as the boundary, already resolved through the
            graph, so it is written by object ID and cannot be misread.

        Returns
        -------
        str
            The ref that now retains ``commit``, for the report to name.

        Raises
        ------
        WheresatRefError
            If Git refuses to write the ref.
        ValueError
            If the branch name would be unsafe in a ref path.

        """
        ref = f"{BOUNDARY_NAMESPACE}/{stack_record_git.encode_ref_component(branch)}"
        status, _, stderr = self.repo.git.update_ref(
            "--create-reflog",
            ref,
            commit,
            with_extended_output=True,
            with_exceptions=False,
        )
        if status != GIT_ANSWERED_YES:
            reported = failure_line(stderr, status)
            msg = f"cannot retain the boundary for {branch!r}: {reported}"
            raise WheresatRefError(msg)
        return ref

    def release(self, op_id: str) -> None:
        """Delete a run's per-run namespace, and only that namespace.

        A console run never holds one to release — the fetch it performs writes
        the durable cache ref — so this is the cleanup a run that transported a
        boundary into its own namespace performs, and the durability suite is
        where it is exercised.

        The refs are enumerated and deleted one at a time rather than by
        prefix, because Git refuses to delete a name that only has refs
        beneath it, and because enumerating leaves the deletion set exactly
        the refs this run created. Git matches the namespace at a slash
        boundary, so a sibling run whose op-id merely starts with this one's
        is not touched.

        Parameters
        ----------
        op_id : str
            Name of the namespace, the one its refs were created under.

        Raises
        ------
        WheresatRefError
            If Git refuses to delete one of the refs.
        ValueError
            If ``op_id`` is not one a per-run namespace can be named by.

        """
        for ref in self._refs_under(_per_run_namespace(op_id)):
            self._delete_ref(ref)

    def _delete_ref(self, ref: str) -> None:
        """Delete one ref of this module's own namespaces.

        Parameters
        ----------
        ref : str
            Ref to delete.

        Raises
        ------
        WheresatRefError
            If Git refuses the deletion.

        """
        status, _, stderr = self.repo.git.update_ref(
            "-d",
            ref,
            with_extended_output=True,
            with_exceptions=False,
        )
        if status != GIT_ANSWERED_YES:
            reported = failure_line(stderr, status)
            msg = f"cannot delete the evidence ref {ref}: {reported}"
            raise WheresatRefError(msg)

    def _restore_held(self, destination: EvidenceRef, held: str | None) -> None:
        """Put the previously held commit back after a failed replacement."""
        if held is not None:
            with contextlib.suppress(WheresatRefError):
                self._restore_ref(destination, held)

    def _restore_ref(self, ref: str, commit: str) -> None:
        """Restore ``ref`` to ``commit`` only if no writer replaced it."""
        status, _, stderr = self.repo.git.update_ref(
            "--create-reflog",
            ref,
            commit,
            "",
            with_extended_output=True,
            with_exceptions=False,
        )
        if status != GIT_ANSWERED_YES:
            reported = failure_line(stderr, status)
            msg = f"cannot restore the evidence ref {ref}: {reported}"
            raise WheresatRefError(msg)

    def _fetch_into_evidence_ref(
        self, remote: str, source_ref: str, destination: EvidenceRef
    ) -> None:
        """Fetch ``source_ref`` from ``remote`` straight into ``destination``.

        The refspec is the whole of what is asked of the remote: nothing else
        is pruned, no tag is brought down, no ``FETCH_HEAD`` is written, and
        submodule recursion is refused, so a populated submodule's repository
        is not written to either. Configured ref mappings are disabled with an
        explicit empty refmap, so a conventional ``remote.<name>.fetch``
        mapping cannot also update a remote-tracking ref outside the evidence
        namespace. The refspec is not forced, so a destination that appeared
        before the fetch is reported rather than silently replaced.

        Parameters
        ----------
        remote : str
            Remote to fetch from, by name.
        source_ref : str
            Ref at the remote holding the evidence, such as
            ``refs/pull/123/head``.
        destination : EvidenceRef
            Ref of the run's evidence namespace to fetch it into.

        Raises
        ------
        WheresatRefError
            If Git refuses the fetch.

        """
        status, _, stderr = self.repo.git.fetch(
            "--no-prune",
            "--no-tags",
            "--no-write-fetch-head",
            "--no-recurse-submodules",
            "--refmap=",
            "--end-of-options",
            remote,
            f"{source_ref}:{destination}",
            env=_EVIDENCE_FETCH_ENV,
            with_extended_output=True,
            with_exceptions=False,
        )
        if status != GIT_ANSWERED_YES:
            reported = failure_line(stderr, status)
            msg = f"cannot fetch {source_ref} from {remote!r}: {reported}"
            raise WheresatRefError(msg)

    def _refs_under(self, namespace: str) -> tuple[str, ...]:
        """Return every ref at or below ``namespace``, in Git's own order."""
        status, output, stderr = self.repo.git.for_each_ref(
            REF_NAME_FORMAT,
            namespace,
            with_extended_output=True,
            with_exceptions=False,
        )
        if status != GIT_ANSWERED_YES:
            reported = failure_line(stderr, status)
            msg = f"cannot list the refs under {namespace}: {reported}"
            raise WheresatRefError(msg)
        return tuple(line for line in str(output).splitlines() if line)
