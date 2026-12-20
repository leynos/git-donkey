"""Protect verified scratch payloads against ordinary concurrent writers.

The permission and lease context used by scratch_remove retains descriptors
until the last unlink and restores modes on files left after a failure.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import os
import signal
import stat
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from git_donkey.scratch_inspect import Inspection


def check_identity(path: Path, info: os.stat_result, current: Inspection) -> None:
    """Reject additions or substitutions, including directory swaps.

    Parameters
    ----------
    path : Path
        Path in the isolated tree.
    info : os.stat_result
        Current identity at that path.
    current : Inspection
        Authorised inventory.

    Raises
    ------
    ValueError
        If this item is unknown or has been replaced.
    """
    if current.entries.get(path) != (info.st_dev, info.st_ino):
        msg = f"Task changed during removal at {path}"
        raise ValueError(msg)


@contextlib.contextmanager
def _temporarily_clear_write_bits(fd: int) -> cabc.Generator[None]:
    """Exclude ordinary opens even if the kernel later expires a lease."""
    info = os.fstat(fd)
    mode = stat.S_IMODE(info.st_mode)
    if info.st_nlink != 1 or mode & (stat.S_ISUID | stat.S_ISGID):
        msg = "Refusing linked or privileged file during cleanup"
        raise ValueError(msg)
    if mode & 0o222:
        os.fchmod(fd, mode & ~0o222)
    try:
        yield
    finally:
        if mode & 0o222 and os.fstat(fd).st_nlink:
            os.fchmod(fd, mode)


def _acquire_read_lease(fd: int) -> None:
    """Use a descriptor-local notification signal and check breaks synchronously."""
    # SIGIO would terminate a CLI by default. Route notifications to
    # the normally ignored SIGURG on this descriptor alone. Check the
    # kernel's lease state synchronously before every unlink.
    fcntl.fcntl(fd, fcntl.F_SETSIG, signal.SIGURG)
    fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_RDLCK)


@contextlib.contextmanager
def make_read_only_and_lease(
    current: Inspection, *, acquire: cabc.Callable[[int], None] = _acquire_read_lease
) -> cabc.Generator[dict[Path, int]]:
    """Clear write permissions and hold read leases through withdrawal.

    Context exit restores original modes on retained files through the
    verified descriptors, including when a later lease or unlink fails.

    Parameters
    ----------
    current : Inspection
        Approved payload identities and digests.
    acquire : callable
        Obtain a read lease on the open descriptor before digest verification.

    Yields
    ------
    dict
        Leased descriptors keyed by path, valid only within the context.

    Raises
    ------
    ValueError
        If the contents or identity changed or a file is unsafe.
    OSError
        If an open, mode change or lease fails.
    """
    with contextlib.ExitStack() as stack:
        leases = {}
        for path, digest in current.contents.items():
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            stream = stack.enter_context(os.fdopen(fd, "rb"))
            check_identity(path, os.fstat(fd), current)
            stack.enter_context(_temporarily_clear_write_bits(fd))
            acquire(fd)
            if hashlib.file_digest(stream, "sha256").digest() != digest:
                msg = f"Task changed after isolation at {path}"
                raise ValueError(msg)
            leases[path] = fd
        yield leases


def check_lease(path: Path, leases: dict[Path, int]) -> None:
    """Refuse an unknown file or a lease that is breaking or expired.

    Parameters
    ----------
    path : Path
        Candidate about to be unlinked.
    leases : dict
        Open descriptors for reviewed items.

    Raises
    ------
    ValueError
        If the lease has expired or a writer is pending.
    """
    fd = leases.get(path)
    if fd is None or fcntl.fcntl(fd, fcntl.F_GETLEASE) != fcntl.F_RDLCK:
        msg = f"Task changed or writer requested access at {path}"
        raise ValueError(msg)
