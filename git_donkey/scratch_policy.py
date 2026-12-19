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

if typ.TYPE_CHECKING:
    from pathlib import PurePath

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
    """Supply the validated facts needed to decide whether review is due."""

    category: Category
    owner: str
    expires_at: dt.datetime | None
    reproducible: bool


def decide(data: Retention, now: dt.datetime) -> str:
    """Determine when an item is due for review without authorizing removal.

    Parameters
    ----------
    data : Retention
        Validated retention facts.
    now : datetime.datetime
        Timezone-aware observation time.

    Returns
    -------
    str
        Retention reason or ``expired`` once review is due.
    """
    if data.category is Category.ACTIVE:
        return "active"
    if data.category is Category.CACHE and not data.reproducible:
        return "not-reproducible"
    if data.expires_at is None:
        return "no-expiry"
    return "expired" if data.expires_at <= now else "unexpired"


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


def validate_source(source: PurePath, root: PurePath, repo: PurePath) -> None:
    """Keep manifests, sidecars and the source checkout in place.

    Parameters
    ----------
    source, root, repo : pathlib.PurePath
        Absolute migration source, sidecar and checkout paths.

    Raises
    ------
    ValueError
        If moving this source would capture a protected location.
    """
    if source.name == "scratch.toml":
        msg = "Cannot migrate an existing manifest"
        raise ValueError(msg)
    if source.is_relative_to(root) or root.is_relative_to(source):
        msg = "Cannot migrate from or around the sidecar"
        raise ValueError(msg)
    if repo.is_relative_to(source):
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


def check_blockers(reasons: list[str]) -> None:
    """Evaluate the observed blockers for an intact move.

    Parameters
    ----------
    reasons : list of str
        Snapshot of the issues reported by inspection.

    Raises
    ------
    ValueError
        If any issue requires keeping the source in place.
    """
    if reasons:
        raise ValueError(reasons)
