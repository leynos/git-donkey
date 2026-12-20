"""Fork-point reads preserve unavailable answers and report adapter failures.

These cases isolate the Git adapter's failure boundary from the command-level
race tests. Git outcomes are supplied explicitly so a permission error, shallow
history or unlogged ref cannot become corroborating boundary evidence.
"""

from __future__ import annotations

import typing as typ
from unittest import mock

import pytest
from git import GitCommandError, Repo

from git_donkey import wheresat_collect, wheresat_fork_points
from git_donkey.stack_record_ports import RefName
from git_donkey.wheresat_errors import ShallowHistoryError, WheresatGraphError

_REF = RefName("refs/heads/main")
_HEAD = "a" * 40


@pytest.fixture
def repository() -> mock.Mock:
    """Return a Git surface with full history and an unchanged populated reflog."""
    repo = mock.Mock(spec=Repo)
    repo.git = mock.Mock()
    repo.git.rev_parse.return_value = "false"
    repo.git.reflog.return_value = "an unchanged reflog entry"
    repo.git.merge_base.return_value = (0, _HEAD, "")
    return repo


def _read(repository: mock.Mock) -> str | None:
    """Ask the adapter with the supplied Git outcomes."""
    return wheresat_fork_points.fork_point(typ.cast("Repo", repository), _REF, _HEAD)


def test_failed_reflog_snapshot_retains_the_git_failure(repository: mock.Mock) -> None:
    """Snapshot failures preserve their cause and identify the unreadable ref."""
    failure = GitCommandError(
        ["git", "reflog", "show"], 128, stderr="permission denied"
    )
    repository.git.reflog.side_effect = failure
    with pytest.raises(
        WheresatGraphError, match="cannot snapshot the reflog"
    ) as caught:
        _read(repository)
    assert caught.value.__cause__ is failure, "the Git failure must remain inspectable"
    assert str(_REF) in str(caught.value), "the diagnostic must identify the reflog"
    repository.git.merge_base.assert_not_called()


def test_failed_fork_point_query_is_not_an_absent_answer(repository: mock.Mock) -> None:
    """Unexpected Git status preserves the diagnostic instead of returning None."""
    repository.git.merge_base.return_value = (128, "", "permission denied")
    with pytest.raises(WheresatGraphError, match="permission denied"):
        _read(repository)


@pytest.mark.parametrize("snapshot", ["", "an unchanged reflog entry"])
def test_absent_git_answer_has_no_candidate(
    repository: mock.Mock, snapshot: str
) -> None:
    """A stable empty source or Git's negative answer supplies no boundary."""
    repository.git.reflog.return_value = snapshot
    repository.git.merge_base.return_value = (1, "", "")
    assert _read(repository) is None, "no fork point must remain an absent candidate"


def test_absent_reflog_cannot_support_a_positive_git_answer(
    repository: mock.Mock,
) -> None:
    """An unlogged current tip is not independently stable fork-point evidence."""
    repository.git.reflog.return_value = ""
    assert _read(repository) is None, (
        "empty snapshots cannot corroborate the merge base"
    )


@pytest.mark.parametrize("answers", [("true",), ("false", "true")])
def test_shallow_history_refuses_before_or_after_query(
    repository: mock.Mock, answers: tuple[str, ...]
) -> None:
    """A graft discovered on either side invalidates the history read."""
    repository.git.rev_parse.side_effect = answers
    with pytest.raises(ShallowHistoryError, match="shallow"):
        _read(repository)


def test_unchanged_reflog_returns_the_commit(repository: mock.Mock) -> None:
    """A successful stable read returns Git's full commit identity."""
    assert _read(repository) == _HEAD, "a stable positive answer must survive unchanged"


def test_changed_reflog_is_an_unanswered_source(repository: mock.Mock) -> None:
    """Different snapshots invalidate even a successful Git answer."""
    repository.git.reflog.side_effect = ["before", "after"]
    with pytest.raises(
        WheresatGraphError, match="changed during fork-point collection"
    ):
        _read(repository)


@pytest.mark.parametrize("answers", [("changed",), ("pinned", "changed")])
def test_collector_rejects_moved_named_target(answers: tuple[str, ...]) -> None:
    """The named target must match the request on both sides of the query."""
    context = mock.Mock(spec=wheresat_collect.CollectionContext)
    context.target_ref = _REF
    context.request = mock.Mock(
        target="pinned", child_tip=_HEAD, target_observation=None
    )
    context.graph = mock.Mock()
    context.graph.resolve.side_effect = answers
    context.graph.fork_point.return_value = _HEAD
    with pytest.raises(WheresatGraphError, match=r"target .* moved"):
        wheresat_collect._fork_point(
            typ.cast("wheresat_collect.CollectionContext", context), _REF
        )


def test_collector_reads_tombstones_without_imposing_target_identity() -> None:
    """A different target does not invalidate a tombstone's own stable evidence."""
    context = mock.Mock(spec=wheresat_collect.CollectionContext)
    context.target_ref = _REF
    context.request = mock.Mock(
        target="pinned", child_tip=_HEAD, target_observation=None
    )
    context.graph = mock.Mock()
    context.graph.resolve.return_value = "a different target"
    context.graph.fork_point.return_value = _HEAD
    tombstone = RefName("refs/stack-tombstones/parent")
    answer = wheresat_collect._fork_point(
        typ.cast("wheresat_collect.CollectionContext", context), tombstone
    )
    assert answer == _HEAD, "tombstone evidence keeps its own fork-point identity"
    context.graph.resolve.assert_not_called()
    context.graph.fork_point.assert_called_once_with(tombstone, _HEAD)
