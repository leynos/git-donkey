"""Withdraw one approved task without sweeping a live directory.

The review service calls ``withdraw`` under the sidecar lock. This adapter
isolates the task by rename and compares a fresh inspection with the approved
one. It unlinks only inventoried entries, using directory descriptors to
avoid following substituted paths. An unexpected entry prevents rmdir.
"""

from __future__ import annotations

import dataclasses
import os
import tempfile
import typing as typ
from pathlib import Path

from git_donkey.scratch_leases import (
    _acquire_read_lease,
    check_identity,
    check_lease,
    make_read_only_and_lease,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey.scratch_blockers import Blocker
    from git_donkey.scratch_inspect import Inspection


class WithdrawalChangedError(ValueError):
    """Preserve evidence of a mismatch during the withdrawal recheck.

    Attributes
    ----------
    isolated : Path
        Quarantine path at the time of inspection.
    blockers : list of Blocker
        Observed dependencies, empty for a fingerprint change alone.
    """

    def __init__(self, isolated: Path, blockers: list[Blocker]) -> None:
        """Keep the observation independent of subsequent rollback."""
        super().__init__()
        self.isolated = isolated
        self.blockers = blockers.copy()


def _stage(parent: Path) -> Path:
    """Keep the private staging directory on the same filesystem."""
    return Path(tempfile.mkdtemp(dir=parent, prefix=".retiring-"))


def _unlink(name: str, fd: int) -> None:
    """Remove a file relative to an open directory."""
    os.unlink(name, dir_fd=fd)


def _rmdir(path: Path, fd: int | None) -> None:
    """Use directory-relative deletion for children and absolute paths for roots."""
    os.rmdir(path, dir_fd=fd)


@dataclasses.dataclass(frozen=True, slots=True)
class Withdrawal:
    """Bind the filesystem and lease operations for one withdrawal.

    Attributes
    ----------
    event : callable
        Record bounded outcomes.
    stage : callable
        Create a private directory under the supplied parent.
    rename : callable
        Move a directory during isolation or rollback.
    unlink : callable
        Remove a file relative to an open directory descriptor.
    rmdir : callable
        Remove a directory with an optional parent descriptor.
    acquire : callable
        Acquire a read lease before checking contents.
    guard : callable
        Check lease ownership immediately before unlinking a file.
    """

    event: cabc.Callable[[str], None]
    stage: cabc.Callable[[Path], Path] = _stage
    rename: cabc.Callable[[Path, Path], object] = Path.rename
    unlink: cabc.Callable[[str, int], None] = _unlink
    rmdir: cabc.Callable[[Path, int | None], None] = _rmdir
    acquire: cabc.Callable[[int], None] = _acquire_read_lease
    guard: cabc.Callable[[Path, dict[Path, int]], None] = check_lease

    def withdraw(
        self,
        path: Path,
        reviewed: Inspection,
        inspect: cabc.Callable[[Path], Inspection],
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
        WithdrawalChangedError
            If inspection after isolation invalidates the review.
        ValueError
            If ownership, contents or identity changed.
        OSError
            If withdrawal fails. A conflicting replacement leaves the detached
            item in the private directory for manual recovery.
        """
        staging = self.stage(path.parent)
        isolated = staging / path.name
        try:
            self.event("quarantine")
            self.rename(path, isolated)
            current = inspect(isolated)
            _verify(isolated, current, reviewed, self.event)
            self._delete(isolated, current)
        except (OSError, ValueError):
            self.event("withdrawal_failed")
            raise
        finally:
            self._rollback(path, isolated)

    def _rollback(self, path: Path, isolated: Path) -> None:
        """Restore a retained task only when its original location is still free."""
        if isolated.exists():
            if os.path.lexists(path):
                return
            self.rename(isolated, path)
            self.event("rollback")
        self.rmdir(isolated.parent, None)

    def _delete(self, isolated: Path, current: Inspection) -> None:
        """Keep the leases alive until the verified entries are gone."""
        with make_read_only_and_lease(current, acquire=self.acquire) as leases:
            self.event("verified")
            self._unlink_reviewed(isolated, current, leases)
            self.event("unlinked")

    def _unlink_reviewed(
        self, path: Path, current: Inspection, leases: dict[Path, int]
    ) -> None:
        """Remove only matching entries, with the manifest last at each level."""
        for name, dirs, files, fd in os.fwalk(path, topdown=False):
            parent = Path(name)
            check_identity(parent, os.fstat(fd), current)
            for directory in dirs:
                info = os.stat(directory, dir_fd=fd, follow_symlinks=False)
                check_identity(parent / directory, info, current)
                self.rmdir(Path(directory), fd)
            for file in sorted(files, key=lambda entry: entry == "scratch.toml"):
                info = os.stat(file, dir_fd=fd, follow_symlinks=False)
                check_identity(parent / file, info, current)
                self.guard(parent / file, leases)
                self.unlink(file, fd)
        check_identity(path, path.lstat(), current)
        self.rmdir(path, None)


def _verify(
    isolated: Path,
    current: Inspection,
    reviewed: Inspection,
    event: cabc.Callable[[str], None],
) -> None:
    """Require the isolated task to match the confirmed review."""
    if current.blockers or current.digest != reviewed.digest:
        event("mismatch")
        raise WithdrawalChangedError(isolated, current.blockers)
