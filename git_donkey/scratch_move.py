"""Apply move policy to an inspected scratch source.

Keep the inspected path and typed reasons together so the CLI can explain
a refusal without repeating the filesystem query.
"""

from __future__ import annotations

import typing as typ

from git_donkey.scratch_blockers import Blocker, MoveBlockedError, check_blockers
from git_donkey.scratch_persistence import _direct

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from git_donkey.scratch_inspect import Inspection


class MoveRefusedError(ValueError):
    """Attach the inspected source to a typed policy refusal.

    Attributes
    ----------
    source : Path
        Location that cannot be moved or updated.
    reasons : list of Blocker
        Dependencies and inspection gaps observed at that location.
    """

    def __init__(self, source: Path, reasons: list[Blocker]) -> None:
        """Preserve the observations for rendering by the caller."""
        super().__init__("Move refused")
        self.source = source
        self.reasons = reasons


def check_move(source: Path, inspect: cabc.Callable[[Path], Inspection]) -> None:
    """Check a best-effort activity snapshot before moving a source intact.

    Parameters
    ----------
    source : Path
        Path to move intact.
    inspect : callable
        Non-following filesystem probe.

    Raises
    ------
    MoveRefusedError
        If the inspection identifies an active dependency.
    ValueError
        If the request or task is unsafe or invalid.
    OSError
        If the source cannot be inspected.
    """
    _direct(source)
    hazards = inspect(source).hazards
    try:
        check_blockers(hazards)
    except MoveBlockedError as exc:
        raise MoveRefusedError(source, hazards) from exc
