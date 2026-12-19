"""Observe Linux processes that depend on a scratch task.

The read-only ``users`` adapter supplies blockers to ``scratch_inspect``.
It checks accessible working directories, file descriptors, file-backed
mappings and inotify watches for the specified user.
"""

import collections.abc as cabc
import contextlib
import os
import re
from pathlib import Path

_WATCH = re.compile(rb"inotify wd:\w+ ino:(\w+) sdev:(\w+) ")


def _watches(info: Path, identities: set[tuple[int, int]]) -> bool:
    """Compare the kernel's raw device numbers and inode pairs."""
    return any(
        (int(device, 16), int(inode, 16)) in identities
        for inode, device in _WATCH.findall(info.read_bytes())
    )


def _uses_task(fd: Path, root: Path, identities: set[tuple[int, int]]) -> bool:
    """Resolve ordinary descriptors by path and anonymous watches by inode."""
    target = fd.readlink()
    if str(target) == "anon_inode:inotify":
        return _watches(fd.parent.parent / "fdinfo" / fd.name, identities)
    return target.is_relative_to(root)


_MAPPING = re.compile(
    rb"^[0-9a-f]+-[0-9a-f]+ \S+ [0-9a-f]+ ([0-9a-f]+):([0-9a-f]+) ([1-9][0-9]*) ",
    re.MULTILINE,
)


def _mapped(proc: Path, identities: set[tuple[int, int]]) -> bool:
    """Match file-backed mappings by device and inode, even after a rename."""
    mappings = _MAPPING.findall((proc / "maps").read_bytes())
    return any(
        (os.makedev(int(major, 16), int(minor, 16)), int(inode)) in identities
        for major, minor, inode in mappings
    )


def _watch_identity(identity: tuple[int, int]) -> tuple[int, int]:
    """Convert userspace dev_t to the kernel representation in fdinfo."""
    device, inode = identity
    return (os.major(device) << 20) | os.minor(device), inode


def _busy(proc: Path, root: Path, watches: set[tuple[int, int]]) -> bool:
    """Check accessible files and watches, tolerating disappearing descriptors."""
    with contextlib.suppress(FileNotFoundError, ProcessLookupError, PermissionError):
        if proc.joinpath("cwd").readlink().is_relative_to(root):
            return True
    for fd in (proc / "fd").iterdir():
        try:
            if _uses_task(fd, root, watches):
                return True
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    return False


def _owned_processes(procfs: Path, uid: int) -> cabc.Iterator[Path]:
    """Filter accessible PID directories before checking live resources."""
    for proc in procfs.iterdir():
        with contextlib.suppress(
            FileNotFoundError, ProcessLookupError, PermissionError
        ):
            if proc.name.isdecimal() and proc.stat().st_uid == uid:
                yield proc


def users(
    root: Path, identities: set[tuple[int, int]], procfs: Path, uid: int
) -> cabc.Iterator[str]:
    """Report observable users of a task at the time of inspection.

    Parameters
    ----------
    root : Path
        Absolute task location.
    identities : set[tuple[int, int]]
        Device and inode pairs from the inspected tree.
    procfs : Path
        Linux process filesystem.
    uid : int
        Owner whose processes are checked.

    Yields
    ------
    str
        Reasons to retain a task. Inaccessible processes still need manual
        review.
    """
    watches = {_watch_identity(identity) for identity in identities}
    if not (procfs / "self/fd").is_dir():
        yield "Process inspection requires procfs"
        return
    for proc in _owned_processes(procfs, uid):
        try:
            if _busy(proc, root, watches) or _mapped(proc, identities):
                yield f"Process {proc.name} uses {root}"
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
