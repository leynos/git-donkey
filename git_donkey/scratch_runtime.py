"""Bind scratch filesystem operations to one command.

Runtime supplies the same clock, writer lock, path checks and inspection
to task readers and transactions. The CLI supplies the observed adapters.
"""

from __future__ import annotations

import contextlib
import dataclasses
import fcntl
import os
import typing as typ
from contextlib import contextmanager
from pathlib import Path

from git_donkey.scratch_persistence import _direct

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import datetime as dt

    from git_donkey.scratch_inspect import Inspection


def validated_root(root: Path) -> Path:
    """Check a sidecar path before use.

    Parameters
    ----------
    root : Path
        Requested directory.

    Returns
    -------
    Path
        Absolute directory without redirection.

    Raises
    ------
    ValueError
        If a path component redirects access.
    """
    path = root.absolute()
    # Check before collapsing parents so that alias/.. cannot hide a link.
    for component in (*reversed(path.parents), path):
        if component.is_symlink():
            msg = f"Refusing redirected path {path}"
            raise ValueError(msg)
    normalized = Path(os.path.normpath(path))
    _direct(normalized)
    return normalized


def validated_source(source: Path) -> Path:
    """Check a migration source and collapse its ``..`` components.

    Parameters
    ----------
    source : Path
        File or directory named by the operator.

    Returns
    -------
    Path
        Absolute path without redirection or ``..``.

    Raises
    ------
    ValueError
        If a path component redirects access.
    OSError
        If the path as written does not lead to an entry.
    """
    collapsed = validated_root(source)
    # Collapsing is lexical: ``missing/../name`` must not become ``name``.
    source.lstat()
    return collapsed


def _exclusive(fd: int) -> None:
    """Acquire the writer lock without telemetry."""
    fcntl.flock(fd, fcntl.LOCK_EX)


@contextmanager
def locked(
    root: Path, *, acquire: cabc.Callable[[int], None] = _exclusive
) -> cabc.Generator[int]:
    """Serialize writers across tasks, including moves between categories.

    Parameters
    ----------
    root : Path
        Existing sidecar directory shared by all writers.

    acquire : callable, optional
        Acquire the exclusive lock, optionally recording the wait.

    Yields
    ------
    int
        Locked directory descriptor valid until the transaction exits.
    """
    fd = os.open(validated_root(root), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        acquire(fd)
        yield fd
    finally:
        os.close(fd)


@dataclasses.dataclass(frozen=True, slots=True)
class Runtime:
    """Inputs provided by the caller for one command.

    Attributes
    ----------
    now : datetime.datetime
        UTC time used for expiry and creation.
    owner : str
        Default task owner.
    inspect : callable
        Filesystem and activity probe.
    lock : callable
        Exclusive sidecar lock shared with cleanup.
    verify : callable
        Validate a task path without following redirected components.
    rename : callable
        Move a payload or directory on the same filesystem.
    inspect_open : callable, optional
        Bind the pinned task descriptor when the probe scans this process.
        Probes without descriptor tracking use the ordinary inspection port.
    """

    now: dt.datetime
    owner: str
    inspect: cabc.Callable[[Path], Inspection]
    lock: cabc.Callable[[Path], contextlib.AbstractContextManager[int]] = locked
    rename: cabc.Callable[[Path, Path], object] = Path.rename
    verify: cabc.Callable[[Path], Path] = validated_root
    inspect_open: cabc.Callable[[int, Path], Inspection] | None = None
