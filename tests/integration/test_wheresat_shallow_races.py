"""A graft that appears or disappears while a history read is in flight.

The port asks whether the repository is shallow on both sides of every
traversal: another process can write or remove ``.git/shallow`` between those
reads, and a listing or negative ancestry answer produced on either side of
that change cannot be trusted. This suite drives that race directly by
replacing ``repo.git`` with a wrapper that mutates the graft immediately after
the traversal returns, so the before and after answers disagree. A full
repository whose graft appears during the read must refuse (or downgrade an
ancestry *no* to ``UNKNOWN``), a shallow repository whose graft disappears
during the read must still refuse, and a repository whose state stays full
must keep answering normally.
"""

from __future__ import annotations

import contextlib
import functools
import typing as typ
from pathlib import Path
from unittest import mock

import pytest

from git_donkey.wheresat_errors import ShallowHistoryError, WheresatGraphError
from git_donkey.wheresat_graph import GitWheresatGraph
from git_donkey.wheresat_records import Ancestry
from tests import git_repo_helpers

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git import Repo
    from git.cmd import Git

pytestmark = pytest.mark.timeout(120)

_REMOTE_OLD: typ.Final = "refs/remotes/origin/old"


class _TogglingGit:
    """A Git surface whose traversal leaves a graft changed behind it."""

    rev_parse: cabc.Callable[..., object]

    def __init__(self, inner: Git, action: cabc.Callable[[], None]) -> None:
        """Wrap ``inner`` and run ``action`` after a traversal."""
        self._inner = inner
        self._action = action
        self.rev_parse = inner.rev_parse
        self.reflog = inner.reflog

    def rev_list(self, *args: object, **kwargs: object) -> object:
        """Run ``rev-list`` and then apply the graft change."""
        result = self._inner.rev_list(*args, **kwargs)
        self._action()
        return result

    def merge_base(self, *args: object, **kwargs: object) -> object:
        """Run ``merge-base`` and then apply the graft change."""
        result = self._inner.merge_base(*args, **kwargs)
        self._action()
        return result


def _full_repo(root: Path) -> tuple[Repo, str, str, str]:
    """Build a full linear repository and return its commits oldest first."""
    repo = git_repo_helpers.seed_repo(root / "repo")
    root_commit = repo.head.commit.hexsha
    repo.git.update_ref(_REMOTE_OLD, root_commit)
    middle = git_repo_helpers.advance(repo, message="The middle")
    tip = git_repo_helpers.advance(repo, message="The tip")
    return repo, root_commit, middle, tip


def _graft(repo: Repo, rev: str) -> None:
    """Write a shallow graft at ``rev``."""
    shallow = Path(repo.git_dir) / "shallow"
    shallow.write_text(f"{repo.git.rev_parse(rev)}\n", encoding="utf-8")


@contextlib.contextmanager
def _toggling_git(
    repo: Repo,
    action: cabc.Callable[[], None],
) -> cabc.Generator[None]:
    """Temporarily replace ``repo.git`` with a wrapper running ``action``."""
    original = repo.git
    wrapper = typ.cast("Git", _TogglingGit(original, action))
    with mock.patch.object(repo, "git", wrapper):
        yield


@pytest.mark.parametrize(
    "operation",
    [
        pytest.param(
            lambda graph, _root, tip: graph.history(tip),
            id="history",
        ),
        pytest.param(
            lambda graph, root, tip: graph.commits_in_range(root, tip),
            id="commits-in-range",
        ),
        pytest.param(
            lambda graph, root, tip: graph.merge_commits_in_range(root, tip),
            id="merges-in-range",
        ),
        pytest.param(
            lambda graph, root, tip: graph.merge_bases(root, tip),
            id="merge-bases",
        ),
        pytest.param(
            lambda graph, _root, tip: graph.fork_point(_REMOTE_OLD, tip),
            id="fork-point",
        ),
    ],
)
@pytest.mark.parametrize(
    "starts_shallow", [False, True], ids=["made-shallow", "made-full"]
)
def test_a_listing_refuses_when_the_graft_changes_during_the_read(
    tmp_path: Path,
    operation: cabc.Callable[[GitWheresatGraph, str, str], object],
    *,
    starts_shallow: bool,
) -> None:
    """A traversal bracketed by opposite shallow answers is not trusted."""
    repo, root_commit, _, tip = _full_repo(tmp_path)
    shallow = Path(repo.git_dir) / "shallow"
    if starts_shallow:
        shallow.write_text(f"{tip}\n", encoding="utf-8")
        action = functools.partial(shallow.unlink, missing_ok=True)
    else:
        action = functools.partial(_graft, repo, tip)

    with _toggling_git(repo, action):
        graph = GitWheresatGraph(repo)
        with pytest.raises(ShallowHistoryError) as refused:
            operation(graph, root_commit, tip)

    assert "shallow" in str(refused.value), (
        f"the refusal must explain the graft: {refused.value}"
    )


@pytest.mark.parametrize(
    "starts_shallow", [False, True], ids=["made-shallow", "made-full"]
)
def test_a_negative_ancestry_answer_is_unknown_when_the_graft_changes(
    tmp_path: Path,
    *,
    starts_shallow: bool,
) -> None:
    """A *no* cannot be trusted when either side of the question is shallow."""
    repo, root_commit, _, tip = _full_repo(tmp_path)
    shallow = Path(repo.git_dir) / "shallow"
    if starts_shallow:
        shallow.write_text(f"{tip}\n", encoding="utf-8")
        action = functools.partial(shallow.unlink, missing_ok=True)
    else:
        action = functools.partial(_graft, repo, tip)

    with _toggling_git(repo, action):
        graph = GitWheresatGraph(repo)

        assert graph.is_ancestor(tip, root_commit) is Ancestry.UNKNOWN, (
            "a negative answer across a graft change must stay unknown"
        )


def test_a_full_repository_keeps_answering_while_its_state_stays_full(
    tmp_path: Path,
) -> None:
    """The control: no graft on either side means normal answers."""
    repo, root_commit, middle, tip = _full_repo(tmp_path)
    graph = GitWheresatGraph(repo)

    assert graph.is_ancestor(tip, root_commit) is Ancestry.NOT_ANCESTOR, (
        "a full repository answers negative ancestry definitively"
    )
    assert graph.is_ancestor(root_commit, tip) is Ancestry.ANCESTOR, (
        "a full repository answers positive ancestry definitively"
    )
    assert graph.history(tip) == (root_commit, middle, tip), (
        "a full repository lists its whole history"
    )
    assert graph.commits_in_range(root_commit, tip) == (middle, tip), (
        "a full repository lists the requested range"
    )
    assert graph.merge_bases(root_commit, tip) == (root_commit,), (
        "a full repository finds the merge base"
    )
    assert not graph.merge_commits_in_range(root_commit, tip), (
        "a linear full repository has no merge commits in range"
    )


def test_a_broken_graph_failure_is_not_mistaken_for_a_shallow_refusal(
    tmp_path: Path,
) -> None:
    """The guard does not turn an ordinary Git fault into a shallow refusal."""
    repo, root_commit, _, _tip = _full_repo(tmp_path)
    graph = GitWheresatGraph(repo)

    with pytest.raises(WheresatGraphError) as failed:
        graph.merge_bases(root_commit, "0" * 40)

    assert not isinstance(failed.value, ShallowHistoryError), (
        "an ordinary graph fault must not be reported as a shallow refusal"
    )
