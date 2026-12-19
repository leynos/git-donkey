"""Fetching the parent's head into the durable cache ref, and what a refusal says.

The head is the whole of what a run reasons about the parent's history from, so
every way of ending up without one is a case here, and they are different facts
rather than one: the run was told not to fetch, no remote names the repository
the head lives in, the head moved between the payload and the fetch, and no ref
at the remote holds it. Each is checked for the class the run reports and for
the account the fault gives, because a refusal that named the wrong one of them
would leave an operator with nothing to act on.

Two of the rungs are pinned by fetching for real, from a repository on disk: the
pull request's own ref, which is the head rather than a branch that may since
have moved, and the head branch, which is what a fork carries when it has no
``refs/pull/<N>/head`` of its own. The remote is configured with the URL the
repository has on GitHub, and a ``url.<path>.insteadOf`` rewrite sends the fetch
to the local repository: the URL is what the command reads to decide which
remote holds the head, the rewrite is what makes Git fetch from here, and the
two disagree on purpose — the reader ignores rewrites, which is the property
this suite would otherwise have to take on trust.

The cache is the reason a run that may not use the network can still answer.
Its check comes before ``--no-fetch`` rather than after it, so the first case
here fetches once and then removes the remote: the second run must answer from
what the first brought down, with nothing left to fetch from.

Usage
-----
Run this module directly with pytest::

    python -m pytest -k test_wheresat_parent_head -q
"""

from __future__ import annotations

import pathlib
import typing as typ

import pytest
from git import Repo

from git_donkey import (
    observability,
    stack_records,
    wheresat_parent_head,
    wheresat_refs,
    wheresat_remotes,
)
from tests import git_repo_helpers
from tests.unit.wheresat_helpers import (
    PR_IDENTITY,
    PR_REPOSITORY,
    ParentPullRequestOverrides,
    parent_pull_request,
)

if typ.TYPE_CHECKING:
    from git_donkey.wheresat_records import ParentPullRequest
    from tests.observability_helpers import RecordingRecorder

_FETCH: typ.Final[observability.Operation] = "evidence_fetch"
"""Operation a run's fetch of the parent's head is recorded under."""

_HEAD_URL: typ.Final = f"https://github.com/{PR_REPOSITORY}"
"""URL the working checkout's remote is configured with."""

_ELSEWHERE_URL: typ.Final = "https://github.com/acme/elsewhere"
"""URL naming a repository the head does not live in."""

_PULL_REF: typ.Final = f"refs/pull/{PR_IDENTITY.number}/head"
"""Ref GitHub serves a pull request's head under."""

_BRANCH_REF: typ.Final = f"refs/heads/{parent_pull_request().head_ref}"
"""Ref a fork serves the head branch under, which is the second rung tried."""

_HEAD_NOT_FETCHED: typ.Final = "not fetched"
"""Wording every refusal shares: the run has no head to reason from."""


def _parent(
    **overrides: typ.Unpack[ParentPullRequestOverrides],
) -> ParentPullRequest:
    """Return the parent pull request as the forge would report it."""
    # The head is not yet fetched, which is the state the payload is in when
    # the fetch begins: ``head_fetched_from`` is what the function under test
    # fills in, so a case that left it set would assert nothing about the
    # fetch. The sentinel is applied before the overrides rather than after
    # them, so a case that named ``head_fetched_from`` would have it and would
    # assert about something other than the fetch — which is why none does.
    payload: ParentPullRequestOverrides = {"head_fetched_from": None}
    payload.update(overrides)
    return parent_pull_request(**payload)


def _origin(root: pathlib.Path) -> Repo:
    """Return the repository the working checkout fetches the head from."""
    return git_repo_helpers.seed_repo(root / "origin")


def _published(origin: Repo, ref: str) -> str:
    """Commit an empty change, point ``ref`` at it, and return the new ID."""
    commit = git_repo_helpers.advance(origin, message=f"Work on {ref}")
    origin.git.update_ref(ref, commit)
    return commit


def _checkout(root: pathlib.Path, *, url: str = _HEAD_URL) -> Repo:
    """Return a checkout whose remote is named by ``url`` and fetches from ``root``."""
    # The remote carries the URL the repository has on GitHub, because that
    # URL is what the command reads to decide which remote holds the head. The
    # rewrite makes the fetch itself run against the repository built beside
    # this checkout, and is deliberately invisible to the command: the
    # configuration reader ignores ``insteadOf``, so everything below happens
    # as it would against GitHub, without a socket.
    repo = Repo.init(root / "work")
    git_repo_helpers.configure_repo(repo)
    repo.git.remote("add", "origin", url)
    repo.git.config(f"url.{(root / 'origin').as_posix()}.insteadOf", url)
    return repo


def _cache_ref(repo: Repo) -> str | None:
    """Return the commit the durable cache ref names, if it names one."""
    return wheresat_refs.GitWheresatRefReader(repo).commit_at(
        wheresat_refs.parent_head_ref(PR_IDENTITY)
    )


def _fetch(
    repo: Repo, parent: ParentPullRequest, *, no_fetch: bool = False
) -> wheresat_parent_head.ParentHeadFetch:
    """Fetch the head of ``parent`` from ``repo``, or report why there is none."""
    remote = wheresat_remotes.named_remote(repo, parent.head_repository)
    return wheresat_parent_head.fetch_parent_head(
        wheresat_parent_head.ParentHeadRefs(
            reader=wheresat_refs.GitWheresatRefReader(repo),
            writer_factory=lambda: wheresat_refs.GitWheresatRefWriter(repo),
        ),
        parent,
        remote=remote,
        no_fetch=no_fetch,
    )


def test_a_second_run_answers_from_the_cache_with_nothing_left_to_fetch_from(
    tmp_path: pathlib.Path, recording_recorder: RecordingRecorder
) -> None:
    """A head a previous run brought down is used without any transport at all.

    The remote is removed between the two runs, so a second run that reached
    for it would fault rather than answer. That is the whole of why the cache
    check comes before ``--no-fetch``: a run that may not use the network still
    has the evidence an earlier run fetched.
    """
    origin = _origin(tmp_path)
    head = _published(origin, _PULL_REF)
    repo = _checkout(tmp_path)
    parent = _parent(head_sha=head)

    first = _fetch(repo, parent)

    assert first.fault is None, "the pull ref holds the head, so the fetch answers"
    assert first.parent is not None, "a fetch that answered has the payload"
    assert first.parent.head_fetched_from == PR_REPOSITORY, (
        "a fetched head comes from the repository the payload names"
    )
    assert _cache_ref(repo) == head, "the fetch should have cached the head"
    assert recording_recorder.outcomes(_FETCH) == ["success"], (
        "the fetch should be recorded as the answer it was"
    )

    repo.git.remote("remove", "origin")
    second = _fetch(repo, parent, no_fetch=True)

    assert second.fault is None, "the cached head answers with no remote to fetch from"
    assert second.parent is not None, "the cached answer carries the payload too"
    assert second.parent.head_fetched_from == PR_REPOSITORY, (
        "a cached head was fetched from the repository the payload names"
    )
    assert recording_recorder.outcomes(_FETCH) == ["success", "success"], (
        "the cached answer should be recorded, and not as a reduced one"
    )


def test_a_run_that_may_not_fetch_leaves_the_head_unfetched(
    tmp_path: pathlib.Path, recording_recorder: RecordingRecorder
) -> None:
    """``--no-fetch`` whose cache misses reports the flag rather than asking.

    The remote here would answer, so a run that checked the cache and then
    fetched anyway would succeed and fail this test: what is pinned is that the
    flag decides, not that the fetch happened to be impossible.
    """
    origin = _origin(tmp_path)
    head = _published(origin, _PULL_REF)
    repo = _checkout(tmp_path)

    fetched = _fetch(repo, _parent(head_sha=head), no_fetch=True)

    assert fetched.parent is None, "a run that may not fetch has no head"
    assert fetched.fault is not None, "and it has a reason for that"
    assert fetched.fault.kind is (
        wheresat_parent_head.ParentHeadFaultKind.NOT_REQUESTED
    ), f"the domain reason should report the declined fetch; it is {fetched.fault!r}"
    assert _cache_ref(repo) is None, "a run that may not fetch should cache nothing"
    assert recording_recorder.outcomes(_FETCH) == ["not_requested"], (
        "the run should record that no fetch was asked for"
    )
    assert not recording_recorder.error_kinds(_FETCH), (
        "a run that asked for no fetch has no failure to class"
    )


def test_a_head_in_a_repository_no_remote_names_is_unavailable(
    tmp_path: pathlib.Path, recording_recorder: RecordingRecorder
) -> None:
    """A fetch is aimed by repository, not by whichever remote is configured.

    The configured remote would serve the head if it were asked — the rewrite
    points at a repository that holds it — so refusing here is the run's own
    decision rather than the transport's: fetching the parent's head from a
    remote that names another repository would read a commit as evidence it is
    not.
    """
    origin = _origin(tmp_path)
    head = _published(origin, _PULL_REF)
    repo = _checkout(tmp_path, url=_ELSEWHERE_URL)

    fetched = _fetch(repo, _parent(head_sha=head))

    assert fetched.fault is not None, "no remote names the head's repository"
    assert fetched.fault.kind is wheresat_parent_head.ParentHeadFaultKind.NO_REMOTE, (
        f"the domain reason should name the missing remote; it is {fetched.fault!r}"
    )
    assert fetched.fault.repository == PR_REPOSITORY, (
        "the refusal names the repository it looked for"
    )
    assert _cache_ref(repo) is None, "nothing should have been fetched"
    assert recording_recorder.outcomes(_FETCH) == ["unavailable"], (
        "the run should record that it had nowhere to fetch from"
    )
    assert not recording_recorder.error_kinds(_FETCH), (
        "nothing failed: the run had no remote to ask"
    )


def test_the_head_is_fetched_from_the_pull_requests_own_ref(
    tmp_path: pathlib.Path,
) -> None:
    """The pull ref answers before the branch, and only the cache ref is written.

    The head branch is given a different commit, so a run that asked the branch
    first would fetch that one and refuse the head as moved. Which of the two
    was fetched is therefore read from the commit the cache ends up holding.
    """
    origin = _origin(tmp_path)
    head = _published(origin, _PULL_REF)
    _published(origin, _BRANCH_REF)
    repo = _checkout(tmp_path)

    fetched = _fetch(repo, _parent(head_sha=head))

    assert fetched.fault is None, "the pull request's own ref holds the head"
    assert _cache_ref(repo) == head, (
        "the pull request's own ref is the one the head came from"
    )
    git_dir = pathlib.Path(str(repo.git.rev_parse("--absolute-git-dir")))
    assert not (git_dir / "FETCH_HEAD").exists(), "the fetch should write no FETCH_HEAD"
    tracked = str(repo.git.for_each_ref("--format=%(refname)", "refs/remotes")).strip()
    assert not tracked, "the fetch should write no remote-tracking ref"


def test_a_fork_head_repository_is_fetched_by_branch(tmp_path: pathlib.Path) -> None:
    """A repository with no pull ref of its own is fetched by head branch.

    A pull request whose head lives in a fork is the case: the fork carries the
    branch, not ``refs/pull/<N>/head``, which exists only at the repository the
    pull request was opened against. Both rungs name the same commit when both
    answer, and the payload's ``head_sha`` is what either is held to.
    """
    origin = _origin(tmp_path)
    head = _published(origin, _BRANCH_REF)
    repo = _checkout(tmp_path)

    fetched = _fetch(repo, _parent(head_sha=head))

    assert fetched.fault is None, "the head branch is the second rung, and answers"
    assert _cache_ref(repo) == head, "the head branch should have been fetched"


def test_a_branch_fallback_fetch_writes_no_remote_tracking_ref(
    tmp_path: pathlib.Path,
) -> None:
    """A configured fetch mapping must not widen the refs an evidence fetch writes.

    The conventional ``remote.origin.fetch`` mapping matches the branch
    fallback's source. Without an explicit empty refmap, Git applies that
    mapping beside the explicit cache refspec and updates
    ``refs/remotes/origin/<head>``, a namespace the command is not permitted to
    write.
    """
    origin = _origin(tmp_path)
    head = _published(origin, _BRANCH_REF)
    repo = _checkout(tmp_path)
    mapping = str(repo.git.config("--get-all", "remote.origin.fetch"))
    assert "+refs/heads/*:refs/remotes/origin/*" in mapping, (
        "the checkout carries the conventional mapping this regression exercises"
    )

    fetched = _fetch(repo, _parent(head_sha=head))

    assert fetched.fault is None, "the branch fallback should supply the head"
    assert _cache_ref(repo) == head, "the explicit cache destination is written"
    tracked = str(repo.git.for_each_ref("--format=%(refname)", "refs/remotes")).strip()
    assert not tracked, "the configured mapping must not update a remote-tracking ref"


def test_a_head_that_moved_is_refused(
    tmp_path: pathlib.Path, recording_recorder: RecordingRecorder
) -> None:
    """A fetched commit the payload does not name is refused, not reasoned from.

    The boundary the run is about to establish would otherwise be a boundary
    for a commit the pull request no longer names, which is the one thing the
    fetch is held to prevent.
    """
    origin = _origin(tmp_path)
    head = _published(origin, _PULL_REF)
    reported = git_repo_helpers.advance(origin, message="The head the payload names")
    repo = _checkout(tmp_path)

    fetched = _fetch(repo, _parent(head_sha=reported))

    assert fetched.parent is None, "a head that moved is not the reported one"
    assert fetched.fault is not None, "and the run says so"
    assert fetched.fault.kind is (
        wheresat_parent_head.ParentHeadFaultKind.MOVED_HEAD
    ), f"the domain reason should report the moved head; it is {fetched.fault!r}"
    assert fetched.fault.pull_request == f"{PR_REPOSITORY}#{PR_IDENTITY.number}", (
        "the refusal names the pull request"
    )
    assert fetched.fault.reported == reported, (
        "the refusal names the commit the pull request reports"
    )
    assert fetched.fault.fetched == head, "the refusal names the commit it fetched"
    assert recording_recorder.outcomes(_FETCH) == ["failure"], (
        "a fetch that obtained the wrong commit failed"
    )
    assert recording_recorder.error_kinds(_FETCH) == ["github_api_error"], (
        "a head that moved is the pull request's own class of failure"
    )


def test_a_head_no_ref_holds_reports_every_attempt(
    tmp_path: pathlib.Path, recording_recorder: RecordingRecorder
) -> None:
    """Both rungs are tried, and the refusal carries what each of them reported.

    A remote holding neither ref is what an operator sees when a fork was
    deleted or a branch renamed: the fault has to be enough to tell that from a
    network failure, so each attempt's own words are kept.
    """
    origin = _origin(tmp_path)
    head = git_repo_helpers.advance(origin, message="The head the payload names")
    repo = _checkout(tmp_path)

    fetched = _fetch(repo, _parent(head_sha=head))

    assert fetched.fault is not None, "no ref at the remote holds the head"
    assert fetched.fault.kind is (wheresat_parent_head.ParentHeadFaultKind.UNFETCHED), (
        f"the domain reason should report an unfetched head; it is {fetched.fault!r}"
    )
    assert any(_PULL_REF in failure for failure in fetched.fault.failures), (
        f"the refusal names the first ref tried; got {fetched.fault.failures!r}"
    )
    assert any(_BRANCH_REF in failure for failure in fetched.fault.failures), (
        f"the refusal names the second ref tried; got {fetched.fault.failures!r}"
    )
    assert _cache_ref(repo) is None, "a fetch that failed leaves no cached head"
    assert recording_recorder.outcomes(_FETCH) == ["failure"], (
        "the run should record that the fetch failed"
    )
    assert recording_recorder.error_kinds(_FETCH) == ["git_command_error"], (
        "a refused fetch is a Git failure rather than an API one"
    )


def test_the_branch_rung_answers_when_the_pull_ref_names_another_commit(
    tmp_path: pathlib.Path,
) -> None:
    """A successful fetch of the wrong commit is not the answer.

    A fork repository that carries its own pull request of the same number
    serves a ``refs/pull/<N>/head`` that points at an unrelated commit. The
    pull ref fetches successfully, so a run that accepted the first fetch
    would refuse the head as moved and never try the branch the docstring names
    as the fallback for exactly this repository. The rung whose commit matches
    the payload is the one that answers.
    """
    origin = _origin(tmp_path)
    head = _published(origin, _BRANCH_REF)
    _published(origin, _PULL_REF)
    repo = _checkout(tmp_path)

    fetched = _fetch(repo, _parent(head_sha=head))

    assert fetched.fault is None, "the head branch holds the head, so the run answers"
    assert fetched.parent is not None, "a fetch that answered has the payload"
    assert _cache_ref(repo) == head, (
        "the cache should hold the reported head, not the pull ref's other commit"
    )


def test_a_parent_in_a_dot_prefixed_repository_is_a_fault_not_a_crash(
    tmp_path: pathlib.Path, recording_recorder: RecordingRecorder
) -> None:
    """``owner/.github`` is a valid GitHub repository but no ref path component.

    GitHub allows a repository whose name begins with a dot, and a ref
    component may not. So the cache ref cannot be built for such a parent, and
    the run has no head to reason from: reporting that as a fetch fault exits
    with the indeterminate status the rest of the run's unanswered questions
    carry, where letting the ``ValueError`` escape would abort the command
    without a report at all.
    """
    origin = _origin(tmp_path)
    head = _published(origin, _PULL_REF)
    repo = _checkout(tmp_path, url="https://github.com/acme/.github")
    identity = stack_records.PullRequestIdentity(repository="acme/.github", number=7)

    fetched = _fetch(
        repo,
        _parent(identity=identity, head_sha=head, head_repository="acme/.github"),
    )

    assert fetched.parent is None, "a ref that cannot be built yields no head"
    assert fetched.fault is not None, "and the run says so"
    assert fetched.fault.kind is (
        wheresat_parent_head.ParentHeadFaultKind.UNNAMEABLE_CACHE
    ), f"the domain reason should report an unnameable cache; it is {fetched.fault!r}"
    assert fetched.fault.repository == "acme/.github", (
        "the refusal names the parent repository"
    )
    assert recording_recorder.outcomes(_FETCH) == ["failure"], (
        "the run should record that the fetch produced no head"
    )


def test_an_evidence_fetch_blocks_the_terminal_prompt(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every evidence-fetch attempt runs without a terminal credential prompt.

    The pull ref fetches another commit and the head branch supplies the
    reported one, so both source attempts run. Each fetch is expected to carry
    ``GIT_TERMINAL_PROMPT=0``; GitPython merges that addition into the inherited
    environment, so configured credential helpers and ``GIT_ASKPASS`` remain
    available while a scripted run never blocks on a prompt.
    """
    origin = _origin(tmp_path)
    head = _published(origin, _BRANCH_REF)
    _published(origin, _PULL_REF)
    repo = _checkout(tmp_path)
    fetch_environments: list[dict[str, str] | None] = []
    git_type = type(repo.git)
    original_execute = git_type.execute

    def recording_execute(
        self: object,
        command: str | typ.Sequence[str],
        *args: object,
        **kwargs: object,
    ) -> object:
        """Record the environment of each Git fetch executed."""
        if "fetch" in command:
            fetch_environments.append(
                typ.cast("dict[str, str] | None", kwargs.get("env"))
            )
        execute = typ.cast("typ.Callable[..., object]", original_execute)
        return execute(self, command, *args, **kwargs)

    monkeypatch.setattr(git_type, "execute", recording_execute)

    fetched = _fetch(repo, _parent(head_sha=head))

    assert fetched.fault is None, "the branch rung supplies the reported head"
    assert fetch_environments == [
        {"GIT_TERMINAL_PROMPT": "0"},
        {"GIT_TERMINAL_PROMPT": "0"},
    ], "both source attempts should disable the terminal credential prompt"


def test_a_stale_cached_head_is_replaced_rather_than_reported(
    tmp_path: pathlib.Path,
) -> None:
    """A cache holding another commit is refetched, not read as the answer.

    A pull request whose head moved between two runs leaves the cache holding
    the commit the first run saw. Answering with it would make the second run's
    boundary a commit the pull request no longer names.
    """
    origin = _origin(tmp_path)
    stale = _published(origin, _PULL_REF)
    repo = _checkout(tmp_path)
    wheresat_refs.GitWheresatRefWriter(repo).fetch_evidence(
        "origin", _PULL_REF, wheresat_refs.parent_head_ref(PR_IDENTITY)
    )
    assert _cache_ref(repo) == stale, "the cache should start holding the stale head"

    head = _published(origin, _PULL_REF)
    fetched = _fetch(repo, _parent(head_sha=head))

    assert fetched.fault is None, (
        "the moved head is at the remote, so the fetch answers"
    )
    assert _cache_ref(repo) == head, "the stale cache entry should have been replaced"


def test_a_failed_replacement_fetch_keeps_the_cached_head(
    tmp_path: pathlib.Path,
) -> None:
    """A failed refresh leaves the previous cached commit in place."""
    origin = _origin(tmp_path)
    stale = _published(origin, _PULL_REF)
    repo = _checkout(tmp_path)
    writer = wheresat_refs.GitWheresatRefWriter(repo)
    destination = wheresat_refs.parent_head_ref(PR_IDENTITY)
    writer.fetch_evidence("origin", _PULL_REF, destination)
    assert _cache_ref(repo) == stale, "the cache should start holding the stale head"
    origin.git.update_ref("-d", _PULL_REF)

    with pytest.raises(wheresat_refs.WheresatRefError):
        writer.fetch_evidence("origin", _PULL_REF, destination)

    assert _cache_ref(repo) == stale, (
        "a fetch that failed must not remove the cached commit it was replacing"
    )
