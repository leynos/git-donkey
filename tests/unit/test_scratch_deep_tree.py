"""Check that the deep trees used by tests are removed when a holder fails."""

import errno
import os
import signal
from pathlib import Path

import pytest

from tests.unit import scratch_deep_tree
from tests.unit.scratch_deep_tree import NAME, holding, make_deep, remove_deep


def test_a_failed_descent_is_cleaned_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The child removes a directory that it made but never entered."""
    # Without the parent's removal, only the child's own can empty the tree.
    monkeypatch.setattr(scratch_deep_tree, "remove_deep", lambda _: None)
    with (
        pytest.raises(AssertionError, match="could not make its tree"),
        holding(tmp_path, "cwd", fault="chdir"),
    ):
        pytest.fail("a holder that failed must not be handed over")

    assert not list(tmp_path.iterdir()), "nothing may be left behind"


@pytest.mark.parametrize("kind", ["cwd", "fd"])
def test_a_holder_that_does_not_end_is_killed_and_cleaned_up(
    tmp_path: Path, kind: str
) -> None:
    """The parent removes the tree that its killed child could not."""
    with (
        pytest.raises(AssertionError, match="must remove what it made"),
        holding(tmp_path, kind, fault="hang", timeout=1) as holder,
    ):
        assert (tmp_path / NAME).is_dir(), "the tree exists while it is held"

    assert not Path(f"/proc/{holder.pid}").exists(), "the holder must be gone"
    assert not list(tmp_path.iterdir()), "nothing may be left behind"


def test_a_holder_killed_from_outside_leaves_nothing(tmp_path: Path) -> None:
    """The parent removes the tree whatever way the child ended."""
    with (
        pytest.raises(AssertionError, match="must remove what it made"),
        holding(tmp_path, "fd") as holder,
    ):
        os.kill(holder.pid, signal.SIGKILL)

    assert not list(tmp_path.iterdir()), "nothing may be left behind"


_BEFORE_FAILURE = 10


def _fail_part_way(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let some directories be made, then report a full disk."""
    real, made = os.mkdir, []

    def mkdir(name: str, *, dir_fd: int) -> None:
        """Make a directory until the limit is reached."""
        if len(made) == _BEFORE_FAILURE:
            raise OSError(errno.ENOSPC, "injected mkdir failure")
        made.append(name)
        real(name, dir_fd=dir_fd)

    monkeypatch.setattr(os, "mkdir", mkdir)


def test_a_partly_made_tree_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure on the way down leaves nothing and is the one reported."""
    _fail_part_way(monkeypatch)
    with pytest.raises(OSError, match="injected mkdir failure"):
        make_deep(tmp_path)

    assert not list(tmp_path.iterdir()), "nothing may be left behind"


def test_a_failed_removal_does_not_hide_the_first_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The removal error is noted on the failure that caused the removal."""

    def refuse(_: Path) -> None:
        """Fail to remove the tree."""
        raise OSError(errno.EBUSY, "injected removal failure")

    _fail_part_way(monkeypatch)
    monkeypatch.setattr(scratch_deep_tree, "remove_deep", refuse)
    with pytest.raises(OSError, match="injected mkdir failure") as raised:
        make_deep(tmp_path)

    monkeypatch.undo()
    remove_deep(tmp_path)
    assert "injected removal failure" in raised.value.__notes__[0], "both named"


def test_a_tree_made_here_is_removed_by_descriptor(tmp_path: Path) -> None:
    """Both helpers work below a path that cannot be spelt in full."""
    make_deep(tmp_path)
    remove_deep(tmp_path)

    assert not list(tmp_path.iterdir()), "nothing may be left behind"
