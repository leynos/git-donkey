"""Exercise scratch retirement against real filesystem and Git state.

Temporary files and repositories exercise the read-only inspector. Generated
payloads check the review fingerprint independently of process activity.
"""

import mmap
import os
import tempfile
from pathlib import Path

import pytest
from git import Repo
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from git_donkey import scratch_inspect as scan
from git_donkey import scratch_render
from git_donkey.scratch_process import Scope
from tests import git_repo_helpers


def test_preview_binds_file_contents(tmp_path: Path) -> None:
    """A same-size rewrite invalidates an otherwise repeatable receipt."""
    item = tmp_path / "log"
    item.write_bytes(b"first")
    before = scan.inspect_source(tmp_path, procfs=Path("/proc"), scope=Scope(-1))
    assert not before.blockers, before.blockers
    assert before.size == item.stat().st_size, "Report payload bytes"
    assert (
        before.digest
        == scan.inspect_source(
            tmp_path, procfs=Path("/proc"), scope=Scope(os.getuid())
        ).digest
    ), "Stable preview"
    item.write_bytes(b"other")
    assert (
        before.digest
        != scan.inspect_source(
            tmp_path, procfs=Path("/proc"), scope=Scope(os.getuid())
        ).digest
    ), "Reject stale receipt"


def test_unsafe_children_are_never_followed(tmp_path: Path) -> None:
    """Never read a FIFO or count an external file in the task size."""
    task = tmp_path / "task"
    task.mkdir()
    external = tmp_path / "external"
    external.write_bytes(b"outside")
    (task / "link").symlink_to(external)
    os.mkfifo(task / "pipe")
    result = scan.inspect_source(task, procfs=Path("/proc"), scope=Scope(os.getuid()))
    assert not result.size, "Only regular files count"
    for name in ("link", "pipe"):
        assert any(name == reason.reference for reason in result.blockers), name


def test_checkouts_block_retirement(tmp_path: Path) -> None:
    """Retain unpublished branches, nested repositories and linked worktrees."""
    repo = git_repo_helpers.seed_repo(tmp_path / "primary")
    linked = tmp_path / "linked"
    repo.git.worktree("add", "--detach", linked)
    assert scan.classify(linked) == "worktree", "Worktree is Git-managed"
    assert scan.classify(tmp_path / "primary") == "repository", "Recognise clone"
    result = scan.inspect_source(
        tmp_path, procfs=Path("/proc"), scope=Scope(os.getuid())
    )
    assert result.git_state, "Report repository state"
    assert any(reason.reference == "linked" for reason in result.blockers), (
        result.blockers
    )
    assert any(reason.reference == "primary" for reason in result.blockers), (
        result.blockers
    )


def test_bare_repository_needs_review(tmp_path: Path) -> None:
    """A bare database is valuable even without a checkout."""
    Repo.init(tmp_path, bare=True)
    assert scan.classify(tmp_path) == "repository", "Recognise bare repositories"
    assert scan.inspect_source(
        tmp_path, procfs=Path("/proc"), scope=Scope(os.getuid())
    ).blockers, "Keep the object database"


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="Requires procfs")
def test_open_descriptor_blocks_retirement(tmp_path: Path) -> None:
    """Even a read-only user of an artefact blocks cleanup."""
    item = tmp_path / "log"
    item.touch()
    with item.open("rb"):
        assert scan.inspect_source(
            tmp_path, procfs=Path("/proc"), scope=Scope(os.getuid())
        ).blockers, "The log is in use"


def test_bind_mount_is_not_scanned(tmp_path: Path) -> None:
    """A same-device bind mount is unsafe even when is_mount misses it."""
    task = tmp_path / "task"
    mount = task / "bind mount"
    mount.mkdir(parents=True)
    (mount / "foreign").write_bytes(b"not owned")
    table = tmp_path / "self/mountinfo"
    table.parent.mkdir()
    escaped = str(mount).replace(" ", r"\040")
    table.write_text(f"21 20 8:2 /src {escaped} rw - ext4 /dev/sda2 rw\n")
    result = scan.inspect_source(task, procfs=tmp_path, scope=Scope(os.getuid()))
    assert not result.size, "No payload under mounts should be read"
    assert result.blockers, "Keep mounted paths"


@pytest.mark.skipif(not Path("/proc/self/maps").is_file(), reason="Requires procfs")
def test_mapping_without_descriptor(tmp_path: Path) -> None:
    """A mapping outlives the source descriptor, even without a duplicate."""
    item = tmp_path / "mapped log"
    item.write_bytes(b"observations")
    with item.open("rb") as stream:
        mapping = mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ, trackfd=False)
    with mapping:
        reasons = scan.inspect_source(
            tmp_path, procfs=Path("/proc"), scope=Scope(os.getuid())
        ).blockers
        assert any(str(os.getpid()) == reason.reference for reason in reasons), reasons


def test_quarantine_keeps_review_identity(tmp_path: Path) -> None:
    """Moving the root preserves the receipt and remaps all absolute names."""
    root = tmp_path / "review"
    child = root / "sub"
    child.mkdir(parents=True)
    (child / "data").touch()
    before = scan.inspect_source(root, procfs=Path("/proc"), scope=Scope(os.getuid()))
    target = root.rename(tmp_path / "quarantine")
    after = scan.inspect_source(target, procfs=Path("/proc"), scope=Scope(os.getuid()))
    assert before.digest == after.digest, "A root rename is not a content change"
    for entry in (target, target / "sub", target / "sub/data"):
        info = entry.stat()
        assert after.entries[entry] == (info.st_dev, info.st_ino), entry


# Filesystem latency under load is outside the receipt invariant.
@settings(deadline=None)
@given(st.binary(), st.binary())
def test_payload_changes_expire_receipt(first: bytes, other: bytes) -> None:
    """Change the payload while preserving inode and modification time."""
    assume(first != other)
    with tempfile.TemporaryDirectory() as name:
        procfs = Path(name)
        (procfs / "self").mkdir()
        (procfs / "self/mountinfo").touch()
        item = procfs / "payload"
        item.write_bytes(first)
        initial = scan.inspect_source(item, procfs=procfs, scope=Scope(os.getuid()))
        timestamp = item.stat().st_mtime_ns
        for changed in (other, bytes(value ^ 1 for value in first)):
            if changed != first:
                item.write_bytes(changed)
                os.utime(item, ns=(timestamp, timestamp))
                new = scan.inspect_source(item, procfs=procfs, scope=Scope(os.getuid()))
                assert initial.digest != new.digest, "Payload substitution"


def test_missing_mount_table(tmp_path: Path) -> None:
    """An unavailable mount table cannot establish safe traversal."""
    with pytest.raises(FileNotFoundError):
        scan.inspect_source(tmp_path, procfs=tmp_path, scope=Scope(os.getuid()))


def test_rendered_observations(tmp_path: Path) -> None:
    """Only presentation joins a relative observation to the inspected root."""
    link = tmp_path / "link"
    link.symlink_to(tmp_path)
    result = scan.inspect_source(tmp_path, procfs=Path("/proc"), scope=Scope(-1))
    assert not hasattr(scan, "explain"), "Inspection must export only observations"
    assert scratch_render.explain(tmp_path, result.hazards) == [
        f"Unsafe entry or mount at {link}"
    ], "Give operators the complete location"
