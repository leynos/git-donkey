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

The lock is advisory and per repository. A linked worktree has its own git
directory inside the one its repository shares, so the lock file is placed in
the common directory rather than the checkout's: every worktree of a
repository writes the same records, and a lock per checkout would let two
writers of one record take different locks and interleave exactly as no lock
would. An ordinary repository's common directory is its git directory, so the
file sits where it always has. It is created on first use and left in place,
because a lock file is a rendezvous point rather than state; it is not a
``*.lock`` file Git itself owns, so it never collides with the record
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
"""Name of the advisory lock file in the repository's common git directory."""


class RecordLockError(RuntimeError):
    """The record lock could not be taken, so no write was attempted."""


@contextlib.contextmanager
def record_lock(repo: Repo) -> cabc.Generator[None]:
    """Hold one exclusive lock over the record's artefacts for one mutation.

    Parameters
    ----------
    repo : Repo
        Repository whose common git directory holds the lock file.

    Yields
    ------
    None
        The lock is held for the duration of the block.

    Raises
    ------
    RecordLockError
        If the lock file cannot be opened or the lock cannot be granted, in
        which case no write is attempted and nothing is left half made.

    """
    path = lock_path(repo)
    try:
        handle = path.open("a+b")
    except OSError as exc:
        msg = f"cannot open the stack-record lock {path}: {exc}"
        raise RecordLockError(msg) from exc
    with handle:
        try:
            _acquire(handle)
        except OSError as exc:
            # The platform abandons an acquisition it will not grant as an
            # OSError: ``msvcrt.LK_LOCK`` gives up after ten attempts rather
            # than waiting for ever. Both store adapters translate this
            # module's error and nothing else, so an acquisition failure has to
            # arrive as one here or it would reach the user as a traceback.
            msg = f"cannot take the stack-record lock {path}: {exc}"
            raise RecordLockError(msg) from exc
        yield


def lock_path(repo: Repo) -> Path:
    """Return the path of ``repo``'s record lock file, creating nothing.

    The file lives in the repository's common directory, which every linked
    worktree of that repository shares. An ordinary repository's common
    directory is its own git directory, so the location is unchanged for it.
    GitPython reads a linked worktree's common directory through its
    ``commondir`` file without resolving the ``..`` components that file
    holds, so the path is normalised here: one file reached through two
    spellings is still one lock, but the path a caller sees should say so.

    Returns
    -------
    Path
        The address of the one lock file this repository's writers contend
        for, whichever checkout asks.

    """
    return Path(repo.common_dir).resolve() / LOCK_FILE_NAME


def _acquire(handle: typ.BinaryIO) -> None:
    """Take an exclusive lock on ``handle``, blocking until it is granted."""
    if sys.platform == "win32":  # pragma: no cover - exercised on CI's Windows runner
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        return
    import fcntl

    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
