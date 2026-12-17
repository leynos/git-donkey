"""Unit contracts for the lock that serialises the stack-record writers.

The lock is an advisory ``flock`` on a file inside the repository, so the
questions these tests ask are about the file and about the platform's locking
rather than about a double's idea of either: two checkouts of one repository
must contend for one file, and a lock the platform refuses to grant must reach
a caller as this module's error rather than as whatever the platform raised.

The store's own serialisation of a refresh behind the lock is in
``test_stack_store.py``, where the two writes the lock spans are asserted.
"""

from __future__ import annotations

import threading
import typing as typ
from pathlib import Path

import pytest
from git import Repo

from git_donkey import (
    stack_record_lock,
    stack_record_ports,
    stack_records,
    stack_store,
    stack_writes,
)
from tests import git_repo_helpers
from tests.unit.stack_store_helpers import CHILD, make_record, make_repo


def _repo_with_linked_worktree(tmp_path: Path) -> tuple[Repo, Repo]:
    """Return a repository and a linked worktree of it, as two repositories.

    The two checkouts share one object store and one configuration: only
    ``git_dir`` differs, which is what makes them the case the lock has to
    cover.

    Returns
    -------
    tuple[Repo, Repo]
        The primary checkout and the linked worktree.

    """
    repo = git_repo_helpers.seed_repo(tmp_path / "repo", branch="main")
    linked_path = tmp_path / "linked"
    repo.git.worktree("add", "-q", "-b", "topic", linked_path.as_posix())
    return repo, Repo(linked_path)


def test_a_linked_worktree_shares_the_record_lock_of_its_repository(
    tmp_path: Path,
) -> None:
    """One repository has one record lock, whichever checkout asks for it.

    GitPython gives a linked worktree its own ``git_dir`` and shares
    ``common_dir`` with the primary checkout. A lock path built from
    ``git_dir`` would therefore give two writers of the same records two
    different locks, which is exactly the interleaving the lock exists to
    prevent: one refresh could publish its anchor, the other complete, and the
    first then write configuration for an anchor it no longer owns.
    """
    repo, linked = _repo_with_linked_worktree(tmp_path)

    assert Path(linked.git_dir) != Path(repo.git_dir), (
        "the two checkouts have their own git directories"
    )
    assert stack_record_lock.lock_path(linked) == stack_record_lock.lock_path(repo), (
        "so the lock is shared through the common directory rather than the "
        "checkout's own"
    )


def test_a_lock_held_in_one_checkout_blocks_a_writer_in_another(
    tmp_path: Path,
) -> None:
    """A writer in a linked worktree waits for the lock its repository holds."""
    repo, linked = _repo_with_linked_worktree(tmp_path)
    acquired = threading.Event()
    errors: list[BaseException] = []

    def other_writer() -> None:
        """Take the lock from the linked checkout, recording what happened."""
        try:
            with stack_record_lock.record_lock(linked):
                acquired.set()
        except BaseException as exc:  # ruff: ignore[blind-except] - surfaced below
            errors.append(exc)

    with stack_record_lock.record_lock(repo):
        thread = threading.Thread(target=other_writer)
        thread.start()
        assert not acquired.wait(timeout=0.5), (
            "a writer in another checkout blocks while the lock is held"
        )

    thread.join(timeout=10)
    assert acquired.is_set(), "and proceeds once the holder releases it"
    assert not errors, f"the waiting writer succeeded, got: {errors}"


def test_a_lock_the_platform_refuses_is_reported_as_the_record_lock_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An acquisition the platform abandons is this module's error, not ``OSError``.

    ``msvcrt.LK_LOCK`` gives up after ten attempts rather than waiting for
    ever, and reports that as ``OSError``; ``flock`` can fail the same way for
    a descriptor it will not lock. Both store adapters translate this module's
    error into the store's, so a platform error escaping the acquisition would
    bypass them and reach the user as a traceback. The acquisition is
    therefore where the translation is made.
    """
    repo = git_repo_helpers.seed_repo(tmp_path / "repo", branch="main")

    def refuse(_handle: typ.BinaryIO) -> None:
        """Refuse the lock the way a platform abandons an acquisition."""
        msg = "deadlock avoided"
        raise OSError(msg)

    monkeypatch.setattr(stack_record_lock, "_acquire", refuse)
    path = stack_record_lock.lock_path(repo)

    with (
        pytest.raises(stack_record_lock.RecordLockError) as excinfo,
        stack_record_lock.record_lock(repo),
    ):
        pytest.fail("no lock was taken, so the block must never run")

    message = str(excinfo.value)
    assert message.startswith(f"cannot take the stack-record lock {path}: "), (
        f"the refusal names the lock that could not be taken, got: {message!r}"
    )
    assert isinstance(excinfo.value.__cause__, OSError), (
        "and keeps the platform's failure reachable as the cause"
    )


def test_a_refused_acquisition_reaches_a_writer_as_the_store_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A writer weighs one lock it could not take, not a platform traceback."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)

    def refuse(_handle: typ.BinaryIO) -> None:
        """Refuse the lock the way a platform abandons an acquisition."""
        msg = "deadlock avoided"
        raise OSError(msg)

    monkeypatch.setattr(stack_record_lock, "_acquire", refuse)

    with pytest.raises(stack_record_ports.StackRecordError, match="cannot take the"):
        stack_writes.GitStackRecordWriter(repo).create(make_record(CHILD, base))

    assert isinstance(
        stack_store.GitStackRecordReader(repo).read(CHILD),
        stack_records.RecordAbsent,
    ), "and nothing was written by the refused write"
