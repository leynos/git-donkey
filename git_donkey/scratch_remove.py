"""Withdraw one approved task without sweeping a live directory.

The review service calls ``withdraw`` under the sidecar lock. This adapter
isolates the task by rename and compares a fresh inspection with the approved
one. It unlinks only inventoried entries, using directory descriptors to
avoid following substituted paths. An unexpected entry prevents rmdir.
"""

from __future__ import annotations

import os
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


def _unlink_reviewed(path: Path, current: Inspection) -> None:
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
        _unlink_reviewed(isolated, current)
    finally:
        if isolated.exists() and not os.path.lexists(path):
            isolated.rename(path)
        staging.rmdir()
