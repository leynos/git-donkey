"""Withdraw one approved task without sweeping a live directory.

The review service calls ``withdraw`` under the sidecar lock. This adapter
isolates the task by rename and compares a fresh inspection with the approved
one. It unlinks only inventoried entries, using directory descriptors to
avoid following substituted paths. An unexpected entry prevents rmdir.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import os
import signal
import tempfile
import typing as typ
from pathlib import Path

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey.scratch_inspect import Inspection


def _check_identity(path: Path, info: os.stat_result, current: Inspection) -> None:
    """Reject additions or substitutions, including directory swaps."""
    if current.entries.get(path) != (info.st_dev, info.st_ino):
        msg = f"Task changed during removal at {path}"
        raise ValueError(msg)


def _lease_files(current: Inspection, stack: contextlib.ExitStack) -> dict[Path, int]:
    """Recheck bytes under Linux read leases before removing any file."""
    leases = {}
    for path, digest in current.contents.items():
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        stream = stack.enter_context(os.fdopen(fd, "rb"))
        _check_identity(path, os.fstat(fd), current)
        # SIGIO would terminate a CLI by default. Route notifications to
        # the normally ignored SIGURG on this descriptor alone. Check the
        # kernel's lease state synchronously before every unlink.
        fcntl.fcntl(fd, fcntl.F_SETSIG, signal.SIGURG)
        fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_RDLCK)
        if hashlib.file_digest(stream, "sha256").digest() != digest:
            msg = f"Task changed after isolation at {path}"
            raise ValueError(msg)
        leases[path] = fd
    return leases


def _check_lease(path: Path, leases: dict[Path, int]) -> None:
    """Refuse an unknown file or a lease that is breaking or expired."""
    fd = leases.get(path)
    if fd is None or fcntl.fcntl(fd, fcntl.F_GETLEASE) != fcntl.F_RDLCK:
        msg = f"Task changed or writer requested access at {path}"
        raise ValueError(msg)


def _unlink_reviewed(path: Path, current: Inspection, leases: dict[Path, int]) -> None:
    """Remove only matching entries, with the manifest last at each level."""
    for name, dirs, files, fd in os.fwalk(path, topdown=False):
        parent = Path(name)
        _check_identity(parent, os.fstat(fd), current)
        for directory in dirs:
            info = os.stat(directory, dir_fd=fd, follow_symlinks=False)
            _check_identity(parent / directory, info, current)
            os.rmdir(directory, dir_fd=fd)
        for file in sorted(files, key=lambda entry: entry == "scratch.toml"):
            info = os.stat(file, dir_fd=fd, follow_symlinks=False)
            _check_identity(parent / file, info, current)
            _check_lease(parent / file, leases)
            os.unlink(file, dir_fd=fd)
    _check_identity(path, path.lstat(), current)
    path.rmdir()


def withdraw(
    path: Path, reviewed: Inspection, inspect: cabc.Callable[[Path], Inspection]
) -> None:
    """Detach, verify and remove a single approved task.

    Parameters
    ----------
    path : Path
        Original task under the locked sidecar.
    reviewed : Inspection
        Fingerprint accepted by the user.
    inspect : callable
        Recheck contents and process activity after the rename.

    Raises
    ------
    ValueError
        If ownership, contents or identity changed.
    OSError
        If withdrawal fails. A conflicting replacement leaves the detached
        item in the private directory for manual recovery.
    """
    staging = Path(tempfile.mkdtemp(dir=path.parent, prefix=".retiring-"))
    isolated = staging / path.name
    try:
        path.rename(isolated)
        current = inspect(isolated)
        if current.blockers or current.digest != reviewed.digest:
            msg = f"Task changed during withdrawal: {current.blockers}"
            raise ValueError(msg)
        with contextlib.ExitStack() as stack:
            leases = _lease_files(current, stack)
            _unlink_reviewed(isolated, current, leases)
    finally:
        if isolated.exists() and not os.path.lexists(path):
            isolated.rename(path)
        staging.rmdir()
