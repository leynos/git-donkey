"""The run's names, resolved before there is any evidence to assess.

A target is resolved as the caller named it. A ref names the reflog the
fork-point question reads, and anything else that resolves to a commit names no
ref and so has no reflog at all. Both are answers, and both are given before a
single boundary is read, which is what makes a question Git cannot put a
failure to start rather than an indeterminate result. The pair of cases here is
exactly that difference: an unanswerable question ends the run as a request
failure that names the target, and a target that names no ref is still a target.

A branch is resolved here too, and a name the record's own refs cannot hold is
refused the same way — as a request failure raised before the run reads
anything, rather than as a ``ValueError`` from the collection phase that would
reach the operator as a traceback once evidence was already being read.

The graph is a double for the failure Git only reaches when it cannot be asked
at all — the same fault the graph's own suite injects by corrupting the object
the quiet question has to parse. The checkout is the real Git-backed adapter
over a temporary repository, so the branch and remote facts come from Git
rather than from a second double. What is under test here is not that Git fails
but what the domain resolver does with the failure: the error class, the name
the refusal carries, and the cause it keeps.

Usage
-----
Run this module directly with pytest::

    python -m pytest -k test_wheresat_request -q
"""

from __future__ import annotations

import dataclasses
import typing as typ

import pytest

from git_donkey import stack_record_git, wheresat_records, wheresat_request
from git_donkey.wheresat_checkout import GitWheresatCheckout
from git_donkey.wheresat_errors import (
    DefaultBranchError,
    DetachedHeadError,
    InvalidBranchNameError,
    InvalidRemoteNameError,
    NoRemoteError,
    RevisionUnnameableError,
    WheresatGraphError,
)
from tests import git_repo_helpers

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from git import Repo

    from git_donkey import wheresat_ports

_COMMIT: typ.Final = "e" * 40
"""A commit nobody has to hold: both cases here answer before Git is read."""

_REFUSAL: typ.Final = "cannot tell whether 'main' names a ref: bad object"
"""What the graph reports when it cannot be asked which ref a revision names."""


@dataclasses.dataclass(frozen=True, slots=True)
class _Graph:
    """A graph that resolves everything and names a ref only when told to fail.

    ``WheresatGraph`` is a protocol of history reads, and this double answers
    the reads resolution is put to. The cast at each call site is what makes
    that a deliberate answer rather than a stub grown until it stopped
    complaining: every other read is a question this module's subject never
    puts.

    Parameters
    ----------
    refusal : str | None
        The fault ``ref_name`` raises, or ``None`` to answer that no ref is
        named.
    symbolic : str | None
        What ``symbolic_ref`` answers, or ``None`` when the ref is not one.
    """

    refusal: str | None = None
    symbolic: str | None = None

    @staticmethod
    def resolve(rev: str) -> str:
        """Return the commit every revision here resolves to."""
        del rev
        return _COMMIT

    def ref_name(self, rev: str) -> str | None:
        """Report the configured fault, or answer that ``rev`` names no ref."""
        del rev
        if self.refusal is None:
            # Nothing is configured to refuse the question, so this graph
            # answers that the revision names no ref of its own.
            return
        raise WheresatGraphError(self.refusal)

    @staticmethod
    def reflog_snapshot(upstream_ref: str) -> str:
        """Return an unchanged observation for the resolution-only ref double."""
        del upstream_ref
        return "unchanged"

    def symbolic_ref(self, name: str) -> str | None:
        """Return what the named symbolic ref points at, or ``None``."""
        del name
        return self.symbolic

    @staticmethod
    def local_branch_ref(branch: str) -> str:
        """Return ``branch``'s local ref path when it is a valid ref component."""
        return f"refs/heads/{stack_record_git.validate_ref_component(branch)}"

    @staticmethod
    def remote_head_ref(remote: str) -> str:
        """Return the remote's symbolic HEAD alias when it is valid."""
        return stack_record_git.remote_head_ref(remote)


class _Repos:
    """A factory that opens test repositories and closes them at teardown.

    Repositories outlive the call that created them so the resolver and its
    checkout adapter can finish their reads, and every one is closed when the
    fixture is torn down even if setup or an assertion fails.
    """

    def __init__(self, root: Path) -> None:
        """Record the directory repositories are created under."""
        self._root = root
        self._open: list[Repo] = []

    def __call__(
        self,
        *,
        branch: str = "main",
        remotes: tuple[str, ...] = (),
        detached: bool = False,
    ) -> Repo:
        """Open and return a seeded repository owned by this factory."""
        repo = git_repo_helpers.seed_repo(self._root / "local", branch=branch)
        self._open.append(repo)
        for name in remotes:
            repo.create_remote(name, f"https://github.com/acme/{name}")
        if detached:
            repo.git.checkout("--detach")
        return repo

    def close(self) -> None:
        """Close every repository this factory opened."""
        for repo in reversed(self._open):
            repo.close()
        self._open.clear()


@pytest.fixture
def repos(tmp_path: Path) -> cabc.Iterator[_Repos]:
    """Yield a repository factory that closes its repositories at teardown.

    Yields
    ------
    _Repos
        A factory owning every repository opened during the test.
    """
    factory = _Repos(tmp_path)
    try:
        yield factory
    finally:
        factory.close()


def _checkout(repo: Repo) -> GitWheresatCheckout:
    """Return the real checkout adapter over ``repo``."""
    return GitWheresatCheckout(repo)


def _target(
    request: wheresat_request.ResolutionRequest,
    graph: _Graph,
    *,
    repos: _Repos,
    repo: Repo | None = None,
) -> tuple[str, str | None, wheresat_records.RefObservation | None]:
    """Return what resolving ``request`` gives over a real repository."""
    resolved = repo if repo is not None else repos()
    return wheresat_request._target(
        request,
        typ.cast("wheresat_ports.WheresatGraph", graph),
        _checkout(resolved),
    )


def test_a_target_git_cannot_be_asked_about_is_a_request_failure(
    repos: _Repos,
) -> None:
    """A question that cannot be put is a failure to start, not a result."""
    graph = _Graph(refusal=_REFUSAL)

    with pytest.raises(RevisionUnnameableError) as refusal:
        _target(
            wheresat_request.ResolutionRequest(target="main"),
            graph,
            repos=repos,
        )

    assert "the target main" in str(refusal.value), (
        "the refusal names which of the run's names could not be asked about"
    )
    assert isinstance(refusal.value.__cause__, WheresatGraphError), (
        "the graph's own failure is kept as the cause"
    )


def test_a_target_that_names_no_ref_is_still_a_target(repos: _Repos) -> None:
    """An object ID resolves to a commit with no reflog, and that is an answer."""
    repo = repos()
    target, ref, observation = _target(
        wheresat_request.ResolutionRequest(target="main"),
        _Graph(),
        repos=repos,
        repo=repo,
    )

    assert target == _COMMIT, "the target is the commit its name resolved to"
    assert observation is None, "an object ID has no ref observation"
    assert ref is None, "a name that is not a ref has no reflog to read"


def test_a_symbolic_ref_git_cannot_read_is_a_request_failure() -> None:
    """A question the graph cannot put is a failure to start, not a traceback.

    The remote's symbolic ``HEAD`` is read to name the default branch, and that
    read is the same kind of question as resolving the target. A graph fault
    there has to be caught and reported as a request failure, or it escapes the
    run's own handler and the command aborts with no report — including no JSON
    envelope for the run asked for one.
    """

    class _FaultingGraph(_Graph):
        """The resolving double, whose symbolic ref read is not answerable."""

        @typ.override
        def symbolic_ref(self, name: str) -> str | None:
            """Report that the remote's symbolic ref cannot be read."""
            msg = f"cannot read what {name} points at: bad symbolic ref"
            raise WheresatGraphError(msg)

    with pytest.raises(DefaultBranchError) as refusal:
        wheresat_request._default_branch_ref(
            "origin", typ.cast("wheresat_ports.WheresatGraph", _FaultingGraph())
        )

    assert isinstance(refusal.value.__cause__, WheresatGraphError), (
        "the graph's own failure is kept as the cause"
    )
    assert "refs/remotes/origin/HEAD" in str(refusal.value), (
        "the refusal should name the ref that could not be read"
    )


def test_a_target_without_onto_uses_the_principal_remote(repos: _Repos) -> None:
    """A request with no target names the default branch the first remote tracks."""
    graph = _Graph(symbolic="refs/remotes/origin/main")
    repo = repos(remotes=("origin", "fork"))

    target, ref, observation = _target(
        wheresat_request.ResolutionRequest(), graph, repos=repos, repo=repo
    )

    assert target == _COMMIT, "the remote's default branch is resolved to a commit"
    assert observation == wheresat_records.RefObservation("unchanged"), (
        "the default target must retain its pre-resolution reflog observation"
    )
    assert ref == "refs/remotes/origin/main", (
        "the target is read from the principal remote's default branch ref"
    )


def test_a_target_without_onto_or_remote_is_a_request_failure(
    repos: _Repos,
) -> None:
    """A checkout with no configured remote cannot name a default branch."""
    with pytest.raises(NoRemoteError) as refusal:
        _target(
            wheresat_request.ResolutionRequest(),
            _Graph(),
            repos=repos,
        )

    assert "no remote to name a default branch" in str(refusal.value), (
        "the refusal says the repository has no remote to name a default branch"
    )


def test_a_branch_no_ref_may_carry_is_a_request_failure(repos: _Repos) -> None:
    """A branch the record's refs cannot hold is refused before anything is read.

    The branch reaches two places a bare name may not: the ref path its record
    is kept under, and the command line of the commands that write it. A value
    such as ``-d`` would otherwise fail where the anchor ref is built, as an
    uncaught ``ValueError`` raised after the run had begun reading evidence. A
    hierarchical name is still a branch and is still accepted.
    """
    checkout = _checkout(repos())
    graph = typ.cast("wheresat_ports.WheresatGraph", _Graph())

    with pytest.raises(InvalidBranchNameError) as refusal:
        wheresat_request._branch(
            wheresat_request.ResolutionRequest(branch="-d"), graph, checkout
        )

    assert "invalid ref path component" in str(refusal.value), (
        "the refusal carries Git's own reason for refusing the value"
    )
    branch, ref = wheresat_request._branch(
        wheresat_request.ResolutionRequest(branch="feature/child"), graph, checkout
    )
    assert branch == "feature/child", (
        "a hierarchical branch name is one the record's refs may mirror"
    )
    assert ref == "refs/heads/feature/child", "the local ref carries the branch"


def test_a_detached_head_with_no_branch_option_is_a_request_failure(
    repos: _Repos,
) -> None:
    """A detached checkout names no branch, so resolution refuses."""
    checkout = _checkout(repos(detached=True))
    graph = typ.cast("wheresat_ports.WheresatGraph", _Graph())

    with pytest.raises(DetachedHeadError) as refusal:
        wheresat_request._branch(wheresat_request.ResolutionRequest(), graph, checkout)

    assert "HEAD is detached" in str(refusal.value), (
        "the refusal explains that no child branch can be read from a detached HEAD"
    )
    branch, _ = wheresat_request._branch(
        wheresat_request.ResolutionRequest(branch="topic"), graph, checkout
    )
    assert branch == "topic", (
        "an explicit branch is still resolved from a detached checkout"
    )


def test_a_remote_no_ref_may_carry_is_a_request_failure(repos: _Repos) -> None:
    """A remote name that cannot be a ref path component is a request failure.

    Without a target the replay target comes from the remote's symbolic
    ``HEAD``, and building that alias validates the remote name. An unsafe
    value must surface as a domain request error rather than an uncaught
    ``ValueError`` escaping the command's handler.
    """
    repo = repos(remotes=("origin",))

    with pytest.raises(InvalidRemoteNameError) as refusal:
        _target(
            wheresat_request.ResolutionRequest(remote="bad?name"),
            _Graph(),
            repos=repos,
            repo=repo,
        )

    assert refusal.value.remote == "bad?name", (
        "the refusal keeps the remote name that could not be used"
    )
    assert "invalid ref path component" in str(refusal.value), (
        "the refusal carries Git's own reason for refusing the remote name"
    )
