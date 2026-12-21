"""The ports a stack-record reader and writer satisfy, and the errors they raise.

The Git-backed implementations live in :mod:`git_donkey.stack_store` and
:mod:`git_donkey.stack_writes`, but the contract they implement belongs to the
domain: a caller that reads a record — the wheresat ladder, its collection
rungs, the parent-head recovery — must be able to type its reader and catch a
failed read without importing GitPython or the Git adapter. This module holds
only the protocol and the bounded errors, so it imports nothing but the record
values.

See ``docs/stack-records.md`` for the read and write contract.
"""

from __future__ import annotations

import dataclasses
import enum
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import datetime as dt

    from git_donkey import stack_records


RefName = typ.NewType("RefName", str)
"""Opaque identifier of a Git ref issued by an adapter.

The domain passes this identifier between its use cases and the graph or
record ports, and uses it as a display label in evidence sources. It never
inspects or constructs a Git ref path; an adapter alone knows how a
``RefName`` maps to the ref store.
"""


class RefreshWarning(enum.Enum):
    """Typed successful refresh states that need caller-facing guidance."""

    COMPLETION_UNCONFIRMED = "completion_unconfirmed"
    PUBLICATION_RECOVERED = "publication_recovered"


class RestorationState(enum.Enum):
    """Explicit completion state of a best-effort record restoration."""

    COMPLETE = "complete"
    INCOMPLETE = "incomplete"


class StackRecordRefresher(typ.Protocol):
    """Write-only access to an existing stack record."""

    def refresh(
        self,
        record: stack_records.StackRecord,
        expected_old: str,
        *,
        expected_record: stack_records.StackRecord,
        completion_clock: cabc.Callable[[], dt.datetime],
    ) -> RefreshWarning | None:
        """Update a record and optionally report a committed metadata warning.

        Parameters
        ----------
        record : stack_records.StackRecord
            New primary record to publish.
        expected_old : str
            Anchor object identity the caller observed.
        expected_record : stack_records.StackRecord
            Complete record observed before assessment.
        completion_clock : collections.abc.Callable[[], datetime.datetime]
            Explicit UTC observation sampled after primary publication.

        Returns
        -------
        RefreshWarning | None
            A typed committed state for caller presentation, or no warning on
            ordinary success.

        """


@dataclasses.dataclass(frozen=True, slots=True)
class SweepOutcome:
    """What a sweep did to each orphan it was given.

    Attributes
    ----------
    rescued : tuple[str, ...]
        Orphans whose recorded tip is preserved in a tombstone.
    cleared : tuple[str, ...]
        Orphans whose record was cleared with no tip to preserve.
    skipped : tuple[str, ...]
        Orphans left untouched because their branch exists again.

    """

    rescued: tuple[str, ...] = ()
    cleared: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()


class StackRecordClock(typ.Protocol):
    """The time source a record reader uses for tombstone expiry.

    A reader asks the clock for the current instant and for the cutoff an
    expiry expression names. The default adapter parses the expression with
    Git's date grammar; tests can supply a fixed instant without backdating
    reflogs or depending on the host clock.
    """

    def now(self) -> int:
        """Return the current instant, in seconds since the epoch."""

    def cutoff(self, expire: str) -> int:
        """Return the instant ``expire`` names, in seconds since the epoch."""


INCOMPLETE_ROLLBACK_NOTE = (
    "Rollback incomplete. Inspect the stack record before retrying."
)
"""Static operator guidance when a failed write cannot restore every step."""


class StackRecordError(RuntimeError):
    """A stack record could not be read or written as the caller required.

    Attributes
    ----------
    restoration_complete : bool | None
        Whether attempted rollback completed, or none when no rollback ran.
        Incomplete rollback adds static guidance without replacing the original
        exception object, arguments or cause.

    """

    restoration_complete: bool | None = None

    def __str__(self) -> str:
        """Render the original failure and any incomplete-rollback guidance."""
        original = super().__str__()
        if self.restoration_complete is False:
            return f"{original}. {INCOMPLETE_ROLLBACK_NOTE}"
        return original


class StackRecordConflictError(StackRecordError):
    """A write found a different record than the caller expected.

    Nothing is written when this is raised, so a caller that loses the race
    still knows the record it read is the record that survives.
    """


class StackRecordReader(typ.Protocol):
    """Read-only access to stack records and tombstones."""

    def read(self, branch: str) -> stack_records.RecordResult:
        """Return a reconciled record, raising StackRecordError if reading fails."""

    def anchor_ref(self, branch: str) -> RefName:
        """Return the opaque ref identifier of ``branch``'s anchor."""

    def anchor(self, branch: str) -> str | None:
        """Return the commit ``branch``'s anchor ref names, if it has one.

        A record's configuration and its anchor can disagree, and the
        reconciliation :meth:`read` performs is deliberately blind to which of
        the two a caller must compare against: a record whose anchor has gone
        still reconciles as a record. A caller about to write one therefore
        reads the ref itself, which is what it passes to the writer as the
        value it expects to find (INV-7).
        """

    def tombstone(self, branch: str) -> str | None:
        """Return the tip preserved when ``branch`` was deleted, if any."""

    def tombstones(self, branch: str) -> tuple[tuple[RefName, str], ...]:
        """Return every preserved tip for ``branch``, with the ref naming it.

        Each pair is ``(ref, commit)``, where ``ref`` is the opaque identifier
        of the ref the adapter read. The primary tombstone is first when it
        exists, followed by any earlier incarnations retained under
        generation-qualified refs. A reader that cannot enumerate them raises
        :class:`StackRecordError` rather than answering that none exist.
        """

    def orphans(self) -> tuple[str, ...]:
        """Return branches with a record and no branch (INV-9 violations)."""

    def branch_tip(self, branch: str) -> str | None:
        """Return the commit the branch ``branch`` names, if it still exists."""

    def rescuable(self, orphans: cabc.Sequence[str]) -> tuple[str, ...]:
        """Return the orphans whose recorded tip a sweep would preserve.

        The read half of the sweep in :mod:`git_donkey.stack_writes`, so a
        caller that must not write — a dry run — can still say which orphans
        would be rescued rather than describing every orphan as if its tip
        survived.
        """

    def preview_outcome(self, orphans: cabc.Sequence[str]) -> SweepOutcome:
        """Classify orphans as a sweep would, without writing anything."""

    def expired(self, expire: str) -> tuple[str, ...]:
        """Return the tombstones older than ``expire``, without deleting them."""

    def expiry(self) -> str:
        """Return the configured retention window, once it is known usable.

        Raises
        ------
        ValueError
            If the window is empty, names no cutoff, or names an instant that
            is not in the past, which is how Git reads an expression it cannot
            parse and is therefore a typo rather than a window.
        """


class StackRecordPublicationUncertainError(StackRecordError):
    """A failed acknowledgement whose primary publication could not be verified."""
