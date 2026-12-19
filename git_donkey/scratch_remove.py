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
from os import unlink
from pathlib import Path

from git_donkey.scratch_leases import (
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


def _unlink_reviewed(path: Path, current: Inspection, leases: dict[Path, int]) -> None:
    """Remove only matching entries, with the manifest last at each level."""
    for name, dirs, files, fd in os.fwalk(path, topdown=False):
        parent = Path(name)
        check_identity(parent, os.fstat(fd), current)
        for directory in dirs:
            info = os.stat(directory, dir_fd=fd, follow_symlinks=False)
            check_identity(parent / directory, info, current)
            os.rmdir(directory, dir_fd=fd)
        for file in sorted(files, key=lambda entry: entry == "scratch.toml"):
            info = os.stat(file, dir_fd=fd, follow_symlinks=False)
            check_identity(parent / file, info, current)
            check_lease(parent / file, leases)
            unlink(file, dir_fd=fd)
    check_identity(path, path.lstat(), current)
    path.rmdir()


def withdraw(
    path: Path,
    reviewed: Inspection,
    inspect: cabc.Callable[[Path], Inspection],
    event: cabc.Callable[[str], None],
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
    event : callable
        Receive bounded operation outcomes.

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
    staging = Path(tempfile.mkdtemp(dir=path.parent, prefix=".retiring-"))
    isolated = staging / path.name
    try:
        event("quarantine")
        path.rename(isolated)
        current = inspect(isolated)
        _verify(isolated, current, reviewed, event)
        with make_read_only_and_lease(current) as leases:
            event("verified")
            _unlink_reviewed(isolated, current, leases)
            event("unlinked")
    except (OSError, ValueError):
        event("withdrawal_failed")
        raise
    finally:
        if isolated.exists() and not os.path.lexists(path):
            isolated.rename(path)
            event("rollback")
        staging.rmdir()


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
