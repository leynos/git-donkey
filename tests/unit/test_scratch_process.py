"""Check scratch process discovery against a synthetic procfs.

A temporary process tree supplies controlled descriptor targets, mappings
and inotify records. These tests need no live watcher or privileged user.
"""

import os
from pathlib import Path

from git_donkey import scratch_process as processes


def test_inotify_watch_matches_device_and_inode(tmp_path: Path) -> None:
    """The same inode on another device must not obstruct cleanup."""
    info = tmp_path / "fdinfo"
    info.write_bytes(b"inotify wd:1 ino:fa sdev:ff mask:fff ignored_mask:0\n")
    assert processes._watches(info, {(0xFF, 0xFA)}), "Watcher covers this task"
    assert not processes._watches(info, {(0xFE, 0xFA)}), "Unrelated device"


def test_process_owner_and_cwd(tmp_path: Path) -> None:
    """Check only the supplied user and tolerate vanished descriptor targets."""
    root = tmp_path / "task"
    procfs = tmp_path / "proc"
    proc = procfs / "123"
    (proc / "fd").mkdir(parents=True)
    (procfs / "self").symlink_to(proc)
    (proc / "cwd").symlink_to(root)
    uid = os.getuid()
    assert list(processes.users(root, set(), procfs, uid)), "Task owner"
    assert not list(processes.users(root, set(), procfs, uid + 1)), "Another user"
    (proc / "cwd").unlink()
    assert not list(processes.users(root, set(), procfs, uid)), "Exited process"
