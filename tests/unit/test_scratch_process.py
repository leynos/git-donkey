"""Check scratch process discovery against a synthetic procfs.

A temporary process tree supplies controlled descriptor targets, mappings
and inotify records. These tests need no live watcher or privileged user.
"""

import os
import typing as typ
from pathlib import Path

import pytest

from git_donkey import scratch_process as processes
from git_donkey.scratch_blockers import Blocker, BlockerKind


def _users(
    root: Path,
    identities: set[tuple[int, int]],
    procfs: Path,
    scope: processes.Scope,
) -> typ.Iterable[Blocker]:
    """Survey the table and state the blockers, with nothing exempt."""
    found = processes.survey(root, identities, procfs, scope)
    return found.state_blockers(scope.reviewed_pids)


def test_inotify_watch_matches_device_and_inode(tmp_path: Path) -> None:
    """The same inode on another device must not obstruct cleanup."""
    info = tmp_path / "fdinfo"
    info.write_bytes(b"inotify wd:1 ino:fa sdev:ff mask:fff ignored_mask:0\n")
    assert processes._watches(info, {(0xFF, 0xFA)}), "Watcher covers this task"
    assert not processes._watches(info, {(0xFE, 0xFA)}), "Unrelated device"


def test_process_owner_and_cwd(tmp_path: Path) -> None:
    """Check only the supplied user and tolerate vanished working directories."""
    root = tmp_path / "task"
    procfs = tmp_path / "proc"
    proc = procfs / "123"
    (proc / "fd").mkdir(parents=True)
    (procfs / "self").symlink_to(proc)
    (proc / "cwd").symlink_to(root)
    (proc / "maps").touch()
    uid = os.getuid()
    assert list(_users(root, set(), procfs, processes.Scope(uid))), "Task owner"
    assert not list(_users(root, set(), procfs, processes.Scope(uid + 1))), (
        "Another user"
    )
    (proc / "cwd").unlink()
    assert not list(_users(root, set(), procfs, processes.Scope(uid))), "Exited process"


def test_inotify_owner(tmp_path: Path) -> None:
    """A watch matches the kernel dev_t (12 major bits, 20 minor bits)."""
    proc = tmp_path / "123"
    (proc / "fd").mkdir(parents=True)
    (proc / "maps").touch()
    (tmp_path / "self").symlink_to(proc)
    (proc / "fd/5").symlink_to("anon_inode:inotify")
    (proc / "fdinfo").mkdir()
    (proc / "fdinfo/5").write_text("inotify wd:1 ino:fa sdev:800002 mask:fff\n")
    for major, matches in ((8, True), (9, False)):
        watch = {(os.makedev(major, 2), 0xFA)}
        owners = _users(
            tmp_path / "task", watch, tmp_path, processes.Scope(os.getuid())
        )
        assert bool(list(owners)) == matches, "Match both device and inode"


@pytest.mark.parametrize("target", ["cwd", "fd", "fdinfo", "maps"])
def test_permission_gap(tmp_path: Path, target: str) -> None:
    """Report each denied observation unless that PID has been reviewed."""
    proc = tmp_path / "321"
    (proc / "fd").mkdir(parents=True)
    (tmp_path / "self").symlink_to(proc)
    (proc / "fd/4").symlink_to("anon_inode:inotify")
    (proc / "fdinfo").mkdir()
    (proc / "fdinfo/4").touch()
    (proc / "maps").touch()

    class LimitedPath(Path):
        """Confine denied reads to this synthetic process table."""

        def readlink(self) -> typ.Self:
            """Deny a selected descriptor or working directory probe."""
            if target in self.parts:
                raise PermissionError
            return super().readlink()

        def read_bytes(self) -> bytes:
            """Deny a selected watch or mapping probe."""
            if target in self.parts:
                raise PermissionError
            return super().read_bytes()

    args = (tmp_path / "task", set(), LimitedPath(tmp_path))
    assert any(
        note == Blocker(BlockerKind.INCOMPLETE, "321")
        for note in _users(*args, processes.Scope(os.getuid()))
    ), target
    assert not list(_users(*args, processes.Scope(os.getuid(), (321,)))), target


def test_external_hard_link(tmp_path: Path) -> None:
    """Find a source opened under another name without a memory mapping."""
    source = tmp_path / "source"
    source.touch()
    alias = tmp_path / "alias"
    alias.hardlink_to(source)
    info = source.stat()
    identities = {(info.st_dev, info.st_ino)}
    with alias.open("rb"):
        users = _users(source, identities, Path("/proc"), processes.Scope(os.getuid()))
        assert Blocker(BlockerKind.PROCESS, str(os.getpid())) in users, (
            "Match file identity"
        )


def test_no_procfs(tmp_path: Path) -> None:
    """Absence of the process table blocks confirmation."""
    users = _users(tmp_path, set(), tmp_path, processes.Scope(os.getuid()))
    assert list(users) == [Blocker(BlockerKind.PROCFS)], "Require procfs"


def test_cwd_alias(tmp_path: Path) -> None:
    """An external cwd with a reviewed directory identity blocks removal."""
    proc = tmp_path / "321"
    (proc / "fd").mkdir(parents=True)
    (tmp_path / "self").symlink_to(proc)
    (proc / "maps").touch()
    alias = tmp_path / "alias"
    alias.mkdir()
    (proc / "cwd").symlink_to(alias)
    info = alias.stat()
    evidence = _users(
        tmp_path / "task",
        {(info.st_dev, info.st_ino)},
        tmp_path,
        processes.Scope(os.getuid()),
    )
    assert Blocker(BlockerKind.PROCESS, "321") in evidence, "Match cwd by identity"


def test_other_process_same_descriptor(tmp_path: Path) -> None:
    """A transaction handle excludes no descriptor in another process."""
    source = tmp_path / "source"
    source.mkdir()
    proc = tmp_path / "proc"
    (proc / "self/fd").mkdir(parents=True)
    other = str(os.getpid() + 1)
    (proc / other / "fd").mkdir(parents=True)
    (proc / other / "fd/4").symlink_to(source)
    scope = processes.Scope(os.getuid(), task_fd=4)
    assert list(_users(source, set(), proc, scope)) == [
        Blocker(BlockerKind.PROCESS, other)
    ], "Keep the matching descriptor in the other PID"
