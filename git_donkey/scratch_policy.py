"""Determine scratch retention, migration eligibility and edit deadlines.

This module accepts typed observations and performs no filesystem access.
The manifest adapter handles schema parsing and preservation of unknown keys.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import enum
import re
import typing as typ

DEFAULT_HOURS = 48
TaskId = typ.NewType("TaskId", str)


class Category(enum.StrEnum):
    """Sidecar directory names, distinct from manifest retention values."""

    ACTIVE = "active"
    EXPERIMENTS = "experiments"
    RECOVERY = "recovery"
    EVIDENCE = "evidence"
    CACHE = "cache"

    @property
    def retention(self) -> str:
        """The manifest spelling for this directory.

        Returns
        -------
        str
            Singular ``experiment`` for ``experiments``, otherwise the directory name.
        """
        return "experiment" if self is Category.EXPERIMENTS else self.value


def validate_task(task: str) -> None:
    """Check that a task identifier names one visible directory.

    Parameters
    ----------
    task : str
        Stable identifier such as ``issue-456-parser-probe``.

    Raises
    ------
    ValueError
        If the identifier contains separators, hidden prefixes or unsafe text.
    """
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", task):
        msg = "Invalid task name. Expected [a-zA-Z0-9][a-zA-Z0-9._-]*"
        raise ValueError(msg)


@dataclasses.dataclass(frozen=True, slots=True)
class Retention:
    """Supply the validated facts needed to decide whether review is due.

    Attributes
    ----------
    category : Category
        Directory that determines the retention rules.
    owner : str
        Person or session responsible for the task.
    expires_at : datetime.datetime or None
        Review deadline, or None when no deadline is recorded.
    reproducible : bool
        Whether a cache can be regenerated without unique data.
    """

    category: Category
    owner: str
    expires_at: dt.datetime | None
    reproducible: bool


class RetentionReason(enum.StrEnum):
    """Explain a decision without coupling authorization to rendered text."""

    ACTIVE = "active"
    UNIQUE = "not-reproducible"
    UNDATED = "no-expiry"
    EXPIRED = "expired"
    UNEXPIRED = "unexpired"


def decide(data: Retention, now: dt.datetime) -> RetentionReason:
    """Determine when an item is due for review without authorizing removal.

    Parameters
    ----------
    data : Retention
        Validated retention facts.
    now : datetime.datetime
        Timezone-aware observation time.

    Returns
    -------
    RetentionReason
        Retention reason or ``expired`` once review is due.
    """
    if data.category is Category.ACTIVE:
        return RetentionReason.ACTIVE
    if _unique_cache(data.category, reproducible=data.reproducible):
        return RetentionReason.UNIQUE
    if data.expires_at is None:
        return RetentionReason.UNDATED
    return (
        RetentionReason.EXPIRED if data.expires_at <= now else RetentionReason.UNEXPIRED
    )


@dataclasses.dataclass(frozen=True, slots=True)
class Metadata:
    """Optional edits to a task, with omitted fields preserved on update.

    Attributes
    ----------
    purpose : str, optional
        Reason for retaining the task.
    owner : str, optional
        Person or session responsible for it.
    hours : int, optional
        Lifetime from the supplied time.
    reproducible : bool, optional
        Whether the artefacts can be regenerated.
    verification : str, optional
        Method used to verify recovery material.
    capture : str, optional
        Method used to collect the data.
    source_ref : str, optional
        Source branch or ref.
    source_commit : str, optional
        Source commit identifier.
    issue : int, optional
        Associated issue number.
    pr : int, optional
        Associated pull request number.
    """

    purpose: str | None = None
    owner: str | None = None
    hours: int | None = None
    reproducible: bool | None = None
    verification: str | None = None
    capture: str | None = None
    source_ref: str | None = None
    source_commit: str | None = None
    issue: int | None = None
    pr: int | None = None

    def deadline(self, now: dt.datetime, *, creating: bool) -> dt.datetime | None:
        """Calculate a new expiry only for creation or explicit renewal.

        Parameters
        ----------
        now : datetime.datetime
            UTC observation time.
        creating : bool
            Whether this is the initial edit.

        Returns
        -------
        datetime.datetime or None
            New deadline, or None to preserve any existing deadline.

        Raises
        ------
        ValueError
            For a negative requested lifetime.
        """
        if self.hours is None and not creating:
            return None
        hours = DEFAULT_HOURS if self.hours is None else self.hours
        if hours < 0:
            msg = "Lifetime cannot be negative"
            raise ValueError(msg)
        return now + dt.timedelta(hours=hours)


@dataclasses.dataclass(frozen=True, slots=True)
class Source:
    """Describe protected locations relative to a proposed migration.

    Attributes
    ----------
    is_manifest : bool
        Whether the source is itself a scratch manifest.
    overlaps_sidecar : bool
        Whether the source contains, equals or lies inside the sidecar.
    contains_checkout : bool
        Whether moving the source would also move the checkout.
    """

    is_manifest: bool
    overlaps_sidecar: bool
    contains_checkout: bool


def validate_source(source: Source) -> None:
    """Keep manifests, sidecars and the source checkout in place.

    Parameters
    ----------
    source : Source
        Location facts supplied by the storage adapter.

    Raises
    ------
    ValueError
        If moving this source would capture a protected location.
    """
    if source.is_manifest:
        msg = "Cannot migrate an existing manifest"
        raise ValueError(msg)
    if source.overlaps_sidecar:
        msg = "Cannot migrate from or around the sidecar"
        raise ValueError(msg)
    if source.contains_checkout:
        msg = "Cannot migrate the checkout or a parent"
        raise ValueError(msg)


def check_promotion(source: Category) -> None:
    """Reject changes away from recovery retention.

    Parameters
    ----------
    source : Category
        Current category of a task changing categories.

    Raises
    ------
    ValueError
        If changing category would downgrade a recovery item.
    """
    if source is Category.RECOVERY:
        msg = "Cannot downgrade recovery retention"
        raise ValueError(msg)


UnknownEntry = typ.NewType("UnknownEntry", str)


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


class UnverifiedRecoveryError(ValueError):
    """Recovery retention requires a verified copy."""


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


def _unique_cache(category: Category, *, reproducible: bool) -> bool:
    """Retain the only copy of any cache entry."""
    return category is Category.CACHE and not reproducible


def check_retention(category: Category, *, reproducible: bool, verified: bool) -> None:
    """Enforce the safeguards for cache and recovery categories.

    Parameters
    ----------
    category : Category
        Destination retention category.
    reproducible : bool
        Whether a replacement can be generated.
    verified : bool
        Whether the manifest supplies non-empty verification evidence.

    Raises
    ------
    ValueError
        If the category cannot safely hold the supplied material.
    UnverifiedRecoveryError
        If the recovery record lacks verification evidence.
    """
    if _unique_cache(category, reproducible=reproducible):
        msg = "Cache data must be reproducible"
        raise ValueError(msg)
    if category is Category.RECOVERY and not verified:
        raise UnverifiedRecoveryError
