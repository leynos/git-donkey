"""Classify sidecar contents and coordinate reviewed task retirement.

The reader port supplies validated records and paths. Review combines
them with explicit observation time, inspection and inventory ports.
Preview is read-only. Removal rechecks consent under an exclusive lock
and delegates filesystem changes to the injected withdrawal adapter.
"""

from __future__ import annotations

import dataclasses
import hashlib
import logging
import typing as typ

from git_donkey.scratch_policy import Category, decide

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import contextlib
    import datetime as dt
    from pathlib import Path

    from git_donkey.scratch_inspect import Inspection
    from git_donkey.scratch_policy import Manifest


_LOGGER = logging.getLogger(__name__)


class TaskReader(typ.Protocol):
    """Provide one validated task without exposing storage mutations."""

    @property
    def category(self) -> Category:
        """The directory's retention category."""
        ...

    @property
    def root(self) -> Path:
        """The owning sidecar."""
        ...

    def read(self) -> Manifest:
        """Return the validated task manifest."""
        ...

    def resolve_path(self) -> Path:
        """Return the verified absolute task location."""
        ...


@dataclasses.dataclass(frozen=True, slots=True)
class Summary:
    """Identify a task and the retention decision at the observation time."""

    path: str
    category: Category
    owner: str
    expires_at: str | None
    reproducible: bool
    recoverable: bool
    reason: str


def describe(task: TaskReader, now: dt.datetime) -> Summary:
    """Classify a task at a fixed time.

    Parameters
    ----------
    task : TaskReaderReader
        Read-only access to the selected task.
    now : datetime.datetime
        Observation time in UTC.

    Returns
    -------
    Summary
        Task identity and retention status.
    """
    data = task.read()
    return Summary(
        str(task.resolve_path()),
        task.category,
        data["owner"],
        data.get("expires_at"),
        data["reproducible"],
        task.category is Category.RECOVERY,
        decide(data, now),
    )


@dataclasses.dataclass(slots=True)
class Inventory:
    """Hold classified tasks and the paths that require manual inspection.

    Attributes
    ----------
    tasks : list of Summary
        Review fields for validated tasks.
    unclassified : list of str
        Absolute paths whose ownership or retention is unknown.
    """

    tasks: list[Summary] = dataclasses.field(default_factory=list)
    unclassified: list[str] = dataclasses.field(default_factory=list)


@dataclasses.dataclass(frozen=True, slots=True)
class Preview(Summary):
    """Bind a candidate to its exact inspection and outstanding blockers."""

    size: int
    git_state: list[str]
    blockers: list[str]
    unclassified: list[str]
    token: str | None


@dataclasses.dataclass(frozen=True, slots=True)
class Receipt:
    """Report one completed withdrawal and the surviving inventory."""

    removed: str
    bytes_removed: int
    review: Preview
    retained: Inventory


def _event(category: Category, result: str) -> None:
    """Report the decision without exposing identifiers or credentials."""
    _LOGGER.info(
        "Scratch review",
        extra={
            "operation": "scratch_review",
            "category": category.value,
            "result": result,
        },
    )


def _preview(item: Summary, inventory: Inventory, observation: Inspection) -> Preview:
    """Issue a receipt token only for an unblocked expired item."""
    blockers = observation.blockers
    if inventory.unclassified:
        blockers.append("Unclassified paths in sidecar")
    if item.reason != "expired":
        blockers.append(item.reason)
    identity = f"{item.path}:{observation.digest}"
    token = None if blockers else hashlib.sha256(identity.encode()).hexdigest()
    return Preview(
        path=item.path,
        category=item.category,
        owner=item.owner,
        expires_at=item.expires_at,
        recoverable=item.recoverable,
        reproducible=item.reproducible,
        reason=item.reason,
        size=observation.size,
        git_state=observation.git_state,
        blockers=blockers,
        unclassified=inventory.unclassified,
        token=token,
    )


def _authorize(
    task: TaskReader, report: Preview, confirm: str, *, authorize_recovery: bool
) -> None:
    """Require an unchanged review and separate consent for recovery items."""
    if confirm != report.token:
        _event(task.category, "token_mismatch")
        msg = f"Blocked or changed candidate: {report.blockers}"
        raise ValueError(msg)
    if task.category is Category.RECOVERY and not authorize_recovery:
        _event(task.category, "recovery_refused")
        msg = "Recovery removal requires --authorize-recovery"
        raise ValueError(msg)


@dataclasses.dataclass(frozen=True, slots=True)
class Review:
    """Apply retention and authorization rules using supplied filesystem ports.

    Parameters
    ----------
    inventory : callable
        Read all classified and unknown paths.
    now : datetime.datetime
        UTC decision time.
    inspect : callable
        Observe a task without changing it.
    lock : callable
        Exclude competing task commands.
    withdraw : callable
        Isolate and verify the approved item before removing it.
    """

    inventory: cabc.Callable[[Path], Inventory]
    now: dt.datetime
    inspect: cabc.Callable[[Path], Inspection]
    lock: cabc.Callable[[Path], contextlib.AbstractContextManager[None]]
    withdraw: cabc.Callable[[Path, Inspection, cabc.Callable[[Path], Inspection]], None]

    def _review(self, task: TaskReader) -> tuple[Preview, Inspection]:
        """Collect read-only observations separately from authorization."""
        item = describe(task, self.now)
        inventory = self.inventory(task.root)
        observation = self.inspect(task.resolve_path())
        report = _preview(item, inventory, observation)
        _event(task.category, "blocked" if report.blockers else "eligible")
        return report, observation

    def preview(self, task: TaskReader) -> Preview:
        """Assess one task without changing the sidecar.

        Parameters
        ----------
        task : TaskReader
            Exact candidate.

        Returns
        -------
        Preview
            Review fields and a token only for an eligible item.
        """
        report, _ = self._review(task)
        return report

    def remove(
        self, task: TaskReader, confirm: str, *, authorize_recovery: bool
    ) -> Receipt:
        """Revalidate a reviewed tree and report what remains.

        Parameters
        ----------
        task : TaskReader
            Exact candidate.
        confirm : str
            Reviewed token.
        authorize_recovery : bool
            Explicit consent for this recovery item.

        Returns
        -------
        Receipt
            Removal receipt with the remaining inventory.
        """
        with self.lock(task.root):
            report, observation = self._review(task)
            _authorize(task, report, confirm, authorize_recovery=authorize_recovery)
            self.withdraw(task.resolve_path(), observation, self.inspect)
            remaining = self.inventory(task.root)
        _event(task.category, "removed")
        return Receipt(report.path, report.size, report, remaining)
