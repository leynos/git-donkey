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

import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey import stack_records


class StackRecordError(RuntimeError):
    """A stack record could not be read or written as the caller required."""


class StackRecordConflictError(StackRecordError):
    """A write found a different record than the caller expected.

    Nothing is written when this is raised, so a caller that loses the race
    still knows the record it read is the record that survives.
    """


class StackRecordReader(typ.Protocol):
    """Read-only access to stack records and tombstones."""

    def read(self, branch: str) -> stack_records.RecordResult:
        """Return the reconciled record for one branch."""

    def anchor_ref(self, branch: str) -> str:
        """Return the ref path of ``branch``'s anchor, whether or not it exists."""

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

    def tombstones(self, branch: str) -> tuple[tuple[str, str], ...]:
        """Return every preserved tip for ``branch``, with the ref naming it.

        Each pair is ``(ref, commit)``. The primary tombstone is first when it
        exists, followed by any earlier incarnations retained under
        generation-qualified refs. A reader that cannot enumerate them raises
        :class:`StackRecordError` rather than answering that none exist.
        """

    def orphans(self) -> tuple[str, ...]:
        """Return branches with a record and no branch (INV-9 violations)."""

    def branch_tip(self, branch: str) -> str | None:
        """Return the commit ``refs/heads/<branch>`` names, if it still exists."""

    def rescuable(self, orphans: cabc.Sequence[str]) -> tuple[str, ...]:
        """Return the orphans whose recorded tip a sweep would preserve.

        The read half of the sweep in :mod:`git_donkey.stack_writes`, so a
        caller that must not write — a dry run — can still say which orphans
        would be rescued rather than describing every orphan as if its tip
        survived.
        """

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
