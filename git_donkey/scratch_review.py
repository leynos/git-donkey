"""Classify sidecar contents and coordinate reviewed task retirement.

The reader port supplies validated records and opaque handles. Review combines
them with explicit observation time, inspection and inventory ports.
Preview is read-only. Removal rechecks consent under an exclusive lock
and delegates filesystem changes to the injected withdrawal adapter.
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git_donkey.scratch_blockers import Blocker, BlockerKind
from git_donkey.scratch_policy import (
    Category,
    RetentionReason,
    TaskId,
    UnknownEntry,
    decide,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import contextlib
    import datetime as dt

    from git_donkey.scratch_policy import Retention


@dataclasses.dataclass(slots=True)
class Observation:
    """Supply the fingerprint, review evidence and reasons to retain a task."""

    size: int = 0
    digest: str = ""
    git_state: list[Blocker] = dataclasses.field(default_factory=list)
    hazards: list[Blocker] = dataclasses.field(default_factory=list)
    publication: list[Blocker] = dataclasses.field(default_factory=list)

    @property
    def blockers(self) -> list[Blocker]:
        """All reasons for retaining this tree during cleanup."""
        return self.hazards + self.publication


class RecoveryAuthorizationError(ValueError):
    """A recovery item requires explicit consent beyond token confirmation."""


class TaskReader[Location](typ.Protocol):
    """Provide one validated task without exposing storage mutations."""

    @property
    def category(self) -> Category:
        """The directory's retention category."""
        ...

    @property
    def root(self) -> Location:
        """The owning sidecar."""
        ...

    @property
    def identifier(self) -> TaskId:
        """The logical identifier within this sidecar."""
        ...

    def retention(self) -> Retention:
        """Read the retention facts for this task.

        Returns
        -------
        Retention
            Validated metadata used by policy.

        Raises
        ------
        OSError
            If the backing store cannot be read.
        ValueError
            If the stored record is invalid.
        """
        ...

    def verify_path(self) -> Location:
        """Return the verified task handle.

        Raises
        ------
        OSError
            If the backing store cannot inspect the location.
        ValueError
            If the identifier or location is invalid.
        """
        ...


@dataclasses.dataclass(frozen=True, slots=True)
class Summary:
    """Identify a task and the retention decision at the observation time."""

    identifier: TaskId
    category: Category
    owner: str
    expires_at: dt.datetime | None
    reproducible: bool
    recoverable: bool
    reason: RetentionReason


def describe(task: TaskReader[object], now: dt.datetime) -> Summary:
    """Classify a task at a fixed time.

    Parameters
    ----------
    task : TaskReader
        Read-only access to the selected task.
    now : datetime.datetime
        Observation time in UTC.

    Returns
    -------
    Summary
        Task identity and retention status.

    Raises
    ------
    OSError
        If the adapter cannot complete its storage operations.
    ValueError
        If the task or the supplied review data is invalid.
    """
    data = task.retention()
    return Summary(
        task.identifier,
        task.category,
        data.owner,
        data.expires_at,
        data.reproducible,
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
    unclassified : list of UnknownEntry
        Sidecar-relative identifiers requiring classification.
    """

    tasks: list[Summary] = dataclasses.field(default_factory=list)
    unclassified: list[UnknownEntry] = dataclasses.field(default_factory=list)


@dataclasses.dataclass(frozen=True, slots=True)
class Preview(Summary):
    """Bind a candidate to its exact inspection and outstanding blockers."""

    size: int
    git_state: list[Blocker]
    blockers: list[Blocker]
    unclassified: list[UnknownEntry]
    token: str | None


@dataclasses.dataclass(frozen=True, slots=True)
class Receipt:
    """Report one completed withdrawal and the surviving inventory."""

    removed: TaskId
    bytes_removed: int
    review: Preview
    retained: Inventory


class ConfirmationError(ValueError):
    """Report a stale confirmation and the current reasons to retain the task."""

    def __init__(self, blockers: list[Blocker]) -> None:
        """Keep review evidence available to the command boundary."""
        super().__init__("Blocked or changed candidate")
        self.blockers = blockers


def _preview(
    item: Summary,
    inventory: Inventory,
    observation: Observation,
    confirm: cabc.Callable[[str], str],
) -> Preview:
    """Issue a receipt token only for an unblocked expired item."""
    blockers = [*observation.blockers]
    if inventory.unclassified:
        blockers.append(Blocker(BlockerKind.UNCLASSIFIED))
    if item.reason is not RetentionReason.EXPIRED:
        blockers.append(Blocker(BlockerKind.RETENTION, item.reason.value))
    token = None if blockers else confirm(observation.digest)
    return Preview(
        identifier=item.identifier,
        category=item.category,
        owner=item.owner,
        expires_at=item.expires_at,
        recoverable=item.recoverable,
        reproducible=item.reproducible,
        reason=item.reason,
        size=observation.size,
        git_state=observation.git_state.copy(),
        blockers=blockers,
        unclassified=inventory.unclassified.copy(),
        token=token,
    )


@dataclasses.dataclass(frozen=True, slots=True)
class Review[Location, T: Observation]:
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
    event : callable
        Receive decisions during a removal command.
    confirmation : callable
        Bind a location and digest to a token.
    """

    inventory: cabc.Callable[[Location], Inventory]
    now: dt.datetime
    inspect: cabc.Callable[[Location], T]
    lock: cabc.Callable[[Location], contextlib.AbstractContextManager[None]]
    withdraw: cabc.Callable[[Location, T, cabc.Callable[[Location], T]], None]

    event: cabc.Callable[[Category, str], None]
    confirmation: cabc.Callable[[Location, str], str]

    def _review(self, task: TaskReader[Location]) -> tuple[Preview, T]:
        """Collect read-only observations separately from authorization."""
        item = describe(task, self.now)
        inventory = self.inventory(task.root)
        path = task.verify_path()
        observation = self.inspect(path)
        report = _preview(
            item, inventory, observation, lambda digest: self.confirmation(path, digest)
        )
        return report, observation

    def preview(self, task: TaskReader[Location]) -> Preview:
        """Assess one task without changing the sidecar.

        Parameters
        ----------
        task : TaskReader
            Exact candidate.

        Returns
        -------
        Preview
            Review fields and a token only for an eligible item.

        Raises
        ------
        OSError
            If the adapter cannot complete its storage operations.
        ValueError
            If the task or the supplied review data is invalid.
        """
        report, _ = self._review(task)
        return report

    def remove(
        self, task: TaskReader[Location], confirm: str, *, authorize_recovery: bool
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

        Raises
        ------
        OSError
            If the adapter cannot complete its storage operations.
        ValueError
            If the task or the supplied review data is invalid.
        RecoveryAuthorizationError
            If the owner has not authorized removal of recovery data.
        """
        with self.lock(task.root):
            report, observation = self._review(task)
            self.event(task.category, "blocked" if report.blockers else "eligible")
            self._authorize(
                task, report, confirm, authorize_recovery=authorize_recovery
            )
            self.withdraw(task.verify_path(), observation, self.inspect)
            remaining = self.inventory(task.root)
        self.event(task.category, "removed")
        return Receipt(report.identifier, report.size, report, remaining)

    def _authorize(
        self,
        task: TaskReader[Location],
        report: Preview,
        confirm: str,
        *,
        authorize_recovery: bool,
    ) -> None:
        """Require an unchanged review and separate consent for recovery items."""
        if confirm != report.token:
            self.event(task.category, "token_mismatch")
            raise ConfirmationError(report.blockers)
        if task.category is Category.RECOVERY and not authorize_recovery:
            self.event(task.category, "recovery_refused")
            raise RecoveryAuthorizationError
