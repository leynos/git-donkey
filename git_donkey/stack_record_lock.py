"""Serialise the writers of one repository's stack records.

A stack record is split across a ref and a configuration section, and no single
Git command is atomic across both. The anchor's compare-and-swap protects one
command, not the record: a refresh writes the anchor and then the four values,
so a second refresh could complete in between and the first would then write
values for an anchor it no longer owns, leaving the anchor and the
configuration describing different updates.

This module holds the one lock the store's writers take around a whole
mutation — validation, both writes, and any rollback — so a create, a refresh,
a sweep, and a prune each see and leave a record whole. It knows nothing about
the record's format: it opens a file under the repository's git directory and
takes an exclusive lock on it, which is a concern separate from the format and
its decisions, so it lives apart from them.

The lock is advisory and per repository. The file is created on first use and
left in place, because a lock file is a rendezvous point rather than state; it
is not a ``*.lock`` file Git itself owns, so it never collides with the record
namespace or with Git's own locking.
"""

from __future__ import annotations

import contextlib
import sys
import typing as typ
from pathlib import Path

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git import Repo

LOCK_FILE_NAME: typ.Final = "git-donkey-stack.lock"
"""Name of the advisory lock file in the repository's git directory."""


class RecordLockError(RuntimeError):
    """The record lock could not be opened, so no write was attempted."""


@contextlib.contextmanager
def record_lock(repo: Repo) -> cabc.Iterator[None]:
    """Hold one exclusive lock over the record's artefacts for one mutation.

    Parameters
    ----------
    repo : Repo
        Repository whose git directory holds the lock file.

    Yields
    ------
    None
        The lock is held for the duration of the block.

    Raises
    ------
    RecordLockError
        If the lock cannot be opened, in which case no write is attempted and
        nothing is left half made.

    """
    path = lock_path(repo)
    try:
        handle = path.open("a+b")
    except OSError as exc:
        msg = f"cannot open the stack-record lock {path}: {exc}"
        raise RecordLockError(msg) from exc
    with handle:
        _acquire(handle)
        yield


def lock_path(repo: Repo) -> Path:
    """Return the path of ``repo``'s record lock file, creating nothing."""
    return Path(repo.git_dir) / LOCK_FILE_NAME


def _acquire(handle: typ.BinaryIO) -> None:
    """Take an exclusive lock on ``handle``, blocking until it is granted."""
    if sys.platform == "win32":  # pragma: no cover - exercised on CI's Windows runner
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        return
    import fcntl

    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
