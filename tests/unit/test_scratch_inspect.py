"""Exercise scratch retirement against real filesystem and Git state."""

import os
from pathlib import Path

import pytest
from git import Repo

from git_donkey import scratch_inspect as scan
from tests import git_repo_helpers


def test_preview_binds_file_contents(tmp_path: Path) -> None:
    """A same-size rewrite invalidates an otherwise repeatable receipt."""
    item = tmp_path / "log"
    item.write_bytes(b"first")
    before = scan.inspect_tree(tmp_path)
    assert not before.blockers, before.blockers
    assert before.size == item.stat().st_size, "Report payload bytes"
    assert before.digest == scan.inspect_tree(tmp_path).digest, "Stable preview"
    item.write_bytes(b"other")
    assert before.digest != scan.inspect_tree(tmp_path).digest, "Reject stale receipt"


def test_unsafe_children_are_never_followed(tmp_path: Path) -> None:
    """Never read a FIFO or count an external file in the task size."""
    task = tmp_path / "task"
    task.mkdir()
    external = tmp_path / "external"
    external.write_bytes(b"outside")
    (task / "link").symlink_to(external)
    os.mkfifo(task / "pipe")
    result = scan.inspect_tree(task)
    assert not result.size, "Only regular files count"
    for name in ("link", "pipe"):
        assert any(name in reason for reason in result.blockers), name


def test_checkouts_block_retirement(tmp_path: Path) -> None:
    """Retain unpublished branches, nested repositories and linked worktrees."""
    repo = git_repo_helpers.seed_repo(tmp_path / "primary")
    linked = tmp_path / "linked"
    repo.git.worktree("add", "--detach", linked)
    assert scan.classify(linked) == "worktree", "Worktree is Git-managed"
    assert scan.classify(tmp_path / "primary") == "repository", "Recognise clone"
    result = scan.inspect_tree(tmp_path)
    assert result.git_state, "Report repository state"
    assert any("linked" in reason for reason in result.blockers), result.blockers
    assert any("primary" in reason for reason in result.blockers), result.blockers


def test_bare_repository_needs_review(tmp_path: Path) -> None:
    """A bare database is valuable even without a checkout."""
    Repo.init(tmp_path, bare=True)
    assert scan.classify(tmp_path) == "repository", "Recognise bare repositories"
    assert scan.inspect_tree(tmp_path).blockers, "Keep the object database"


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="Requires procfs")
def test_open_descriptor_blocks_retirement(tmp_path: Path) -> None:
    """Even a read-only user of an artefact blocks cleanup."""
    item = tmp_path / "log"
    item.touch()
    with item.open("rb"):
        assert scan.inspect_tree(tmp_path).blockers, "The log is in use"


def test_bind_mount_is_not_scanned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A same-device bind mount is unsafe even when is_mount misses it."""
    task = tmp_path / "task"
    mount = task / "bind mount"
    mount.mkdir(parents=True)
    (mount / "foreign").write_bytes(b"not owned")
    table = tmp_path / "mountinfo"
    escaped = str(mount).replace(" ", r"\040")
    table.write_text(f"21 20 8:2 /src {escaped} rw - ext4 /dev/sda2 rw\n")
    monkeypatch.setattr(scan, "_MOUNTINFO", table)
    result = scan.inspect_tree(task)
    assert not result.size, "No payload under mounts should be read"
    assert result.blockers, "Keep mounted paths"


def test_inotify_watch_matches_device_and_inode(tmp_path: Path) -> None:
    """The same inode on another device must not obstruct cleanup."""
    info = tmp_path / "fdinfo"
    info.write_bytes(b"inotify wd:1 ino:fa sdev:ff mask:fff ignored_mask:0\n")
    assert scan._watches(info, {(0xFF, 0xFA)}), "Watcher covers this task"
    assert not scan._watches(info, {(0xFE, 0xFA)}), "Unrelated device"
