"""Classify scratch dependencies independently of inspection and rendering.

Filesystem and process adapters supply observations. The review and storage
services consume these typed reasons to decide whether movement is safe.
The command renderer supplies all operator-facing wording for these reasons.
"""

import enum
import typing as typ


class BlockerKind(enum.Enum):
    """Distinguish observations that prevent moving or withdrawing a task."""

    UNSAFE = enum.auto()
    WORKTREE = enum.auto()
    PUBLICATION = enum.auto()
    PROCFS = enum.auto()
    PROCESS = enum.auto()
    INCOMPLETE = enum.auto()
    UNCLASSIFIED = enum.auto()
    RETENTION = enum.auto()


class Blocker(typ.NamedTuple):
    """Record a reason with an optional relative entry, PID or retention code.

    Attributes
    ----------
    kind : BlockerKind
        Reason the operation needs attention.
    reference : str
        Relative entry name, process ID or retention code for this kind.
        Empty when the reason applies without a specific reference.
    """

    kind: BlockerKind
    reference: str = ""


def git_blocker(reference: str, *, linked: bool, registrations: bool) -> Blocker:
    """Distinguish linked worktrees from independent publication checks.

    Parameters
    ----------
    reference : str
        Relative path of the Git entry.
    linked : bool
        Whether a worktree pointer was found.
    registrations : bool
        Whether the repository has worktree registrations.

    Returns
    -------
    Blocker
        Worktree dependencies prevent migration. Other repositories require
        publication review before removal.
    """
    kind = BlockerKind.WORKTREE if linked or registrations else BlockerKind.PUBLICATION
    return Blocker(kind, reference)


class MoveBlockedError(ValueError):
    """An observed dependency prevents an intact move."""


def check_blockers(reasons: list[Blocker]) -> None:
    """Evaluate the observed blockers for an intact move.

    Parameters
    ----------
    reasons : list of Blocker
        Snapshot of the issues reported by inspection.

    Raises
    ------
    MoveBlockedError
        If any issue requires keeping the source in place.
    """
    if reasons:
        raise MoveBlockedError(reasons)
