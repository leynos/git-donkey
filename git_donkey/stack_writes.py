"""Write stack records, anchors, and tombstones through Git.

This is the write half of the record store, and :mod:`git_donkey.stack_store`
is the read half: between them they are the only modules in the package that
touch a record's two artefacts, so no command builds a ref path, parses a
configuration value, or decides for itself which of two artefacts wins. The
format and its pure decisions live in :mod:`git_donkey.stack_records`.

A caller that only reads holds a
:class:`~git_donkey.stack_store.StackRecordReader` and cannot write through it.
The writers here are constructed only by a caller that will write: ``git
donkey`` at branch birth, ``git plonk`` around a deletion, and ``git wheresat``
under ``--record``.

Three properties are maintained here rather than left to the callers.

- **A record is created, never overwritten.** ``create`` refuses unless the
  branch has no record at all, and the anchor write carries an empty
  expected-old value, so a concurrent writer loses rather than silently
  winning. ``refresh`` carries the value the caller expects and lets Git's own
  compare-and-swap decide, so nothing is written when the expectation is stale
  (INV-7).
- **A failed write is undone rather than half made.** The anchor is written
  before the four configuration values, so a create that cannot write them
  removes the anchor it created and a refresh puts back the values it replaced
  and moves the anchor back. A record with an anchor and an incomplete set of
  values is one the reader reports as malformed, which is the state this
  prevents.
- **A tombstone is written before the branch it names is deleted.** Preserving
  a tip and clearing a live record are separate writes because the deletion
  they surround is not forced: Git refuses a branch another worktree holds
  checked out, and a reference-transaction hook can refuse any deletion at all.
  A caller writes the tombstone while the branch still names the tip, deletes
  the branch, and clears the record only once the branch has gone, so a refused
  deletion leaves a branch that still attests its own boundary. Clearing first
  would lose the tip outright. A tombstone beside a live record, on a branch
  that is still there, is the state an interrupted deletion leaves, and the
  sweep leaves it alone: a live branch keeps the record that attests its own
  boundary, and a tombstone is evidence that a deletion started, not that it
  finished. The reverse case is ``create``, which retires any tombstone still
  naming the branch, so no pair of artefacts ever describes one branch as both
  live and deleted (INV-10).

See ``docs/stack-records.md`` for the contract these methods implement, and
``docs/adrs/adr-0005-shared-stack-records.md`` for why the record is shared.

Notes
-----
Every ref written here is written with ``--create-reflog``, because a ref
outside ``refs/heads/`` gets no reflog by default and a tombstone's age is read
from its own reflog.

"""

from __future__ import annotations

import contextlib
import dataclasses
import typing as typ

from git import GitCommandError

from git_donkey import observability, stack_records, stack_store

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_MISSING_CONFIG_KEY: typ.Final = 5
_MISSING_OBJECT: typ.Final = 128
"""What Git exits with when the object a command was handed does not exist."""
_STALE_REF: typ.Final = "is at "
"""Git's own wording for a ref that no longer holds a write's expected value.

It cannot be recognised by status alone: a lock file that already exists is a
refusal with the same status, and the two are opposite findings — one is a
tombstone this prune must leave alone and the other is a record it could not
delete.
"""


class StackRecordWriter(stack_store.StackRecordReader, typ.Protocol):
    """Write access. Constructed only by a caller that will write."""

    def create(self, record: stack_records.StackRecord) -> None:
        """Write a record that must not already exist.

        Uses an empty expected-old value on the anchor ref, so a concurrent
        writer loses rather than silently overwrites (AXIOM-4).
        """

    def refresh(self, record: stack_records.StackRecord, expected_old: str) -> None:
        """Update an existing record, requiring the current anchor value."""

    def preserve_tip(self, branch: str, tip: str) -> None:
        """Write ``branch``'s tombstone, which preserves ``tip`` for its children.

        A tombstone is written whether or not ``branch`` had a record of its
        own. That is the common case, not an edge case: a parent created from
        the trunk is not itself stacked and so has no record, yet its tip is
        exactly what a surviving child needs for the ``parent-history-intact``
        gate.

        A caller about to delete the branch writes this first, because the tip
        is only readable while the branch names it.
        """

    def clear_record(self, branch: str) -> None:
        """Remove ``branch``'s live record: its anchor ref and configured values.

        A caller that deletes the branch calls this only after the deletion has
        happened, so a refusal to delete leaves the record beside the branch it
        describes. Clearing a record whose branch has already gone removes the
        anchor the deletion left behind, and is not an error when there is
        nothing left to clear.
        """

    def sweep(self, orphans: cabc.Sequence[str]) -> tuple[str, ...]:
        """Convert orphaned records into tombstones; return those salvageable."""

    def prune(self, expire: str) -> tuple[str, ...]:
        """Delete tombstones older than ``expire``; return those deleted."""


def _ref_moved(exc: GitCommandError) -> bool:
    """Return whether Git refused because the ref held another value."""
    return _STALE_REF in (exc.stderr or "")


def _git_failure(exc: GitCommandError) -> str:
    """Return the most specific line Git reported for ``exc``."""
    lines = (exc.stderr or "").strip().splitlines()
    if lines:
        return lines[0]
    return f"git exited with status {exc.status}"


def refusal_kind(exc: BaseException) -> observability.ErrorKind | None:
    """Return the kind of failure a refused stack-record operation reports.

    Four failures can reach a caller from one operation, and an operator reads
    them differently: a conflict says the branch already had a record or the
    anchor moved under the write, a malformed record says the record could not
    be read back or the branch name would be unsafe in a ref path, a Git error
    says a command the store does not wrap failed, and any other store error
    says only that the operation did not happen. The conflict is named through
    its own class rather than the base error it derives from, because an
    existing record and an anchor write that lost the race are the same
    finding.

    Parameters
    ----------
    exc : BaseException
        The error the store raised, or that escaped it unwrapped.

    Returns
    -------
    observability.ErrorKind | None
        The kind to record, or ``None`` for a store error that says nothing
        beyond the operation having failed. The vocabulary has no kind for
        that, and one is not invented here: the step's outcome carries the
        finding.

    """
    match exc:
        case stack_store.StackRecordConflictError():
            return "stack_record_conflict"
        case ValueError():
            return "stack_record_malformed"
        case GitCommandError():
            return "git_command_error"
        case _:
            return None


@dataclasses.dataclass(frozen=True, slots=True)
class GitStackRecordWriter(stack_store.GitStackRecordReader):
    """Git-backed writes of stack records, anchors, and tombstones.

    This class is constructed only by a caller that will write: ``git donkey``
    at branch birth, ``git plonk`` around a deletion, and ``git wheresat``
    under ``--record``. A caller that only reads holds a
    :class:`~git_donkey.stack_store.GitStackRecordReader` and cannot write
    through it.

    Parameters
    ----------
    repo : Repo
        Repository holding the configuration and the refs.

    """

    def create(self, record: stack_records.StackRecord) -> None:
        """Write ``record`` for a branch that must not already have one.

        The anchor ref is written with an empty expected-old value, which is
        the create-only gate: a concurrent creator loses and this call raises
        without having changed anything the other writer can see. The four
        configuration values are written only after the anchor exists, so a
        refused create never rewrites the values of the record that won. A
        tombstone for the same branch is retired last, because a name that is
        live again must not still be described by the tip of its previous incarnation.

        Parameters
        ----------
        record : stack_records.StackRecord
            The record to store at branch birth.

        Raises
        ------
        stack_store.StackRecordConflictError
            If the branch already has a record, if the anchor ref appeared
            between the check and the write, or if the anchor cannot be
            created at that path at all, such as when ``<branch>/...`` already
            holds it (AXIOM-12). Nothing has been written in any of those
            cases.
        stack_store.StackRecordError
            If a configuration value cannot be written, or if the branch's
            tombstone cannot be retired once they have been. The anchor this
            call created and the values it wrote are removed again, so the
            branch is left as it was found rather than half recorded, and a
            create that cannot retire a tombstone leaves the branch described
            by that tombstone rather than by both it and a live record.
        KeyboardInterrupt
            If the process is interrupted after the anchor was published. The
            same undo runs before the interrupt is re-raised, because Ctrl-C
            arrives between two Git commands and would otherwise leave the
            half-record the undo exists to prevent.
        ValueError
            If the record is not one this package's reader reads back, or the
            branch name would be unsafe in a ref path. Nothing has been
            written in those cases either.

        """
        values = stack_records.record_values(record)
        match self.read(record.branch):
            case stack_records.RecordAbsent():
                pass
            case _:
                msg = (
                    f"the branch {record.branch!r} already has a stack record; "
                    "an existing record is refreshed with its expected old value"
                )
                raise stack_store.StackRecordConflictError(msg)
        self._write_anchor(record, expected_old="")
        # The anchor, the four values and the tombstone's retirement are one
        # commit boundary. A partial set of keys reads back as a malformed
        # record, the anchor is what makes the branch look recorded at all, and
        # a live record beside a tombstone describes one branch as both live and
        # deleted, so any failure among the three — including the Ctrl-C that
        # bypasses the store's own errors — takes back what this call wrote.
        try:
            self._write_configuration(record, values)
            self._retire_tombstone(record.branch)
        except (stack_store.StackRecordError, KeyboardInterrupt):
            self._undo_write(record, expected_old="", previous={})
            raise

    def refresh(self, record: stack_records.StackRecord, expected_old: str) -> None:
        """Update a record, requiring the anchor to still hold ``expected_old``.

        The anchor is written first, with Git's compare-and-swap enforcing the
        expectation, so a stale caller changes nothing at all. An
        ``expected_old`` of ``""`` therefore means "the anchor must not exist",
        which is Git's own reading of an empty expected value.

        Parameters
        ----------
        record : stack_records.StackRecord
            The record to store.
        expected_old : str
            The commit the caller observed in the anchor ref, or ``""`` when it
            observed no anchor at all.

        Raises
        ------
        stack_store.StackRecordConflictError
            If the anchor ref does not hold ``expected_old``, or cannot be
            written at all. Nothing has been written in either case.
        stack_store.StackRecordError
            If a configuration value cannot be written. The values and the
            anchor are put back as this call found them, so a failed refresh
            leaves the record unrefreshed rather than half updated.
        KeyboardInterrupt
            If the process is interrupted after the anchor was moved. The same
            repair runs before the interrupt is re-raised.
        ValueError
            If the record is not one this package's reader reads back, or the
            branch name would be unsafe in a ref path. Nothing has been
            written in those cases either.

        """
        values = stack_records.record_values(record)
        previous = self._branch_config(record.branch)
        self._write_anchor(record, expected_old=expected_old)
        try:
            self._write_configuration(record, values)
        except (stack_store.StackRecordError, KeyboardInterrupt):
            # The record the caller found is put back rather than deleted, so a
            # refresh that fails part way through changes nothing at all. A
            # Ctrl-C is undone the same way and then re-raised, because it is
            # the process stopping rather than a refusal the caller can weigh.
            self._undo_write(record, expected_old=expected_old, previous=previous)
            raise

    def sweep(self, orphans: cabc.Sequence[str]) -> tuple[str, ...]:
        """Clear the records of branches that no longer exist.

        A record that still parses is converted into a tombstone naming the
        child tip it recorded, which is the strongest statement about the
        deleted branch that survives. A record that does not parse is cleared
        without inventing anything, and an orphan whose tombstone already
        exists keeps the tombstone it has, because a tip observed before the
        deletion is never replaced by one recorded earlier.

        Every orphan is read before the first record is cleared: the tips are
        taken under one configuration listing, so the run asks Git about the
        configuration once rather than once per name, and a name whose record
        cannot be read stops the sweep while the records are still whole.

        Parameters
        ----------
        orphans : cabc.Sequence[str]
            Branch names to clear, as reported by ``orphans``. Names without a
            record are ignored, so a caller may pass a stale list.

        Returns
        -------
        tuple[str, ...]
            The orphans whose recorded tip is now preserved in a tombstone,
            whether this call wrote it or found it, in the order they were
            supplied.

        Raises
        ------
        ValueError
            If a branch name would be unsafe in a ref path.

        """
        with self._one_configuration_listing():
            tips = tuple((branch, self._orphan_tip(branch)) for branch in orphans)
        return tuple(branch for branch, tip in tips if self._sweep_one(branch, tip))

    def prune(self, expire: str) -> tuple[str, ...]:
        """Delete tombstones written before ``expire``.

        The age of a tombstone is the time in its own reflog, which is why
        every tombstone write here creates one. A tombstone whose age cannot be
        read is kept, so an unreadable timestamp never shortens a parent's
        life. Git parses ``expire`` with its own date grammar, in which an
        unparsable expression means "now"; callers that accept the value from
        configuration should check it first.

        Parameters
        ----------
        expire : str
            A Git date expression, such as ``90.days.ago``. Tombstones older
            than it are deleted.

        Returns
        -------
        tuple[str, ...]
            The branches whose tombstones were deleted, in sorted order.

        Raises
        ------
        ValueError
            If ``expire`` is empty or Git reports no cutoff for it.

        """
        classified = self._expired_generations(expire)
        deleted = [
            branch
            for branch, tip in classified.items()
            if self._delete_ref_if_present(
                stack_records.tombstone_ref_path(branch), expected_old=tip
            )
        ]
        return tuple(sorted(deleted))

    def _sweep_one(self, branch: str, tip: str | None) -> bool:
        """Clear one orphan's record, reporting whether a tombstone stands.

        The tip is the one the sweep already read for ``branch``, so this call
        writes rather than reads the record: everything the sweep asks Git
        about the records is asked before the first of them is cleared. The one
        thing it does read again is the branch itself, because the sweep's list
        is a claim about a moment that another command can overtake: a branch
        recreated between the listing and this call would otherwise have its
        record cleared and a tombstone written for a name that is live again.

        Parameters
        ----------
        branch : str
            Branch whose record is cleared.
        tip : str | None
            The tip the sweep read for ``branch``, or ``None`` when its record
            carried none.

        Returns
        -------
        bool
            Whether a tombstone for ``branch`` stands, whether this call wrote
            it or found one already there. A branch that exists again is not
            touched, so it is reported as neither.

        Raises
        ------
        ValueError
            If the branch name would be unsafe in a ref path.

        """
        if self.branch_tip(branch) is not None:
            # Recreated after the sweep classified it: a live branch keeps the
            # record that attests its own boundary, whatever the stale list
            # said, so nothing is written and nothing is cleared.
            return False
        if tip is not None and self.tombstone(branch) is None:
            if not self._commit_tip(branch, tip):
                # The recorded tip has been collected, so there is no commit to
                # preserve. Clearing the record is still the repair the sweep
                # exists for, but no tombstone is invented for a missing object.
                self.clear_record(branch)
                return False
            # A tombstone that appeared after classification names a tip
            # observed later than the one this sweep read, so it is the stronger
            # evidence and is kept rather than replaced: the expected-old value
            # makes Git refuse, and the refusal is the answer this call wanted.
            with contextlib.suppress(stack_store.StackRecordError):
                self._preserve_tip(branch, tip, expected_old="")
        self.clear_record(branch)
        return tip is not None

    def _commit_tip(self, branch: str, tip: str) -> bool:
        """Return whether ``tip`` still resolves to a commit in this repository.

        A record's anchor keeps the boundary alive, not the tip it recorded, so
        ``git gc`` can collect that tip after the branch that named it is gone.
        The check is made before a tombstone is written, because a tombstone is
        the only record the tip would then have and writing one for a missing
        object both fails and stops the sweep at a record it could not mop up.

        Parameters
        ----------
        branch : str
            Branch the tip was recorded for, used only in the return message.
        tip : str
            Object ID the record names as the tip it observed.

        Returns
        -------
        bool
            Whether the object is present and is a commit.

        Raises
        ------
        stack_store.StackRecordError
            If Git could not answer for a reason other than the object being
            missing, which is a repository this call cannot reason about rather
            than one it may clear.

        """
        try:
            self.repo.git.cat_file("-e", f"{tip}^{{commit}}")
        except GitCommandError as exc:
            if exc.status == _MISSING_OBJECT:
                return False
            msg = f"cannot read the recorded tip of {branch!r}: {_git_failure(exc)}"
            raise stack_store.StackRecordError(msg) from exc
        return True

    def _write_anchor(
        self, record: stack_records.StackRecord, expected_old: str
    ) -> None:
        """Write the anchor ref, requiring ``expected_old`` to be its value."""
        ref = stack_records.base_ref_path(record.branch)
        try:
            self.repo.git.update_ref("--create-reflog", ref, record.base, expected_old)
        except GitCommandError as exc:
            detail = _git_failure(exc)
            msg = f"cannot write the anchor for {record.branch!r}: {detail}"
            raise stack_store.StackRecordConflictError(msg) from exc

    def _write_configuration(
        self,
        record: stack_records.StackRecord,
        values: cabc.Mapping[stack_records.RecordKey, str],
    ) -> None:
        """Write the record's four configuration values.

        A Git refusal is reported as a failed record write rather than as the
        Git error itself, because both callers have already published an anchor
        by the time this runs and both respond by undoing that anchor. The
        reader's cached listing is discarded first, whether or not the write
        reaches its last value, so no later read is answered from what the
        configuration held before.

        Raises
        ------
        stack_store.StackRecordError
            If a value cannot be written, with Git's own explanation.

        """
        self._forget_config_entries()
        for key, value in values.items():
            try:
                self.repo.git.config(
                    "--local", f"branch.{record.branch}.{key.value}", value
                )
            except GitCommandError as exc:
                msg = (
                    f"cannot write {key.value} for {record.branch!r}: "
                    f"{_git_failure(exc)}"
                )
                raise stack_store.StackRecordError(msg) from exc

    def _undo_write(
        self,
        record: stack_records.StackRecord,
        *,
        expected_old: str,
        previous: cabc.Mapping[str, str],
    ) -> None:
        """Put a branch's record back as a write that then failed found it.

        The record keys are cleared and ``previous`` is restored in their
        place: empty for a create, whose branch had no record, and the branch's
        own values for a refresh. The anchor is moved back to ``expected_old``
        under the commit this call wrote, so the repair cannot undo a writer
        that followed it, and an empty ``expected_old`` — a create — asks for
        the anchor this call made to be deleted instead.

        The repair is best effort. A failure here is not reported, because the
        caller is already being told its write failed and a second error would
        replace that one; what it leaves is a record the next read reports as
        malformed, which is the state this call exists to avoid. Every step is
        repaired on its own for the same reason: a step that fails leaves the
        rest repaired rather than abandoning the record part way back, and the
        anchor is moved before the values are restored so that the boundary a
        reader needs is the repair that is attempted first. Both the Git error
        and the record error this class reports it as are suppressed, because a
        ref moved by hand and a value Git refuses to unset are the same thing
        here: a step this call could not repair.

        Parameters
        ----------
        record : stack_records.StackRecord
            The record the failed write was writing.
        expected_old : str
            The anchor value the failed write required, which is the value the
            anchor held before it.
        previous : cabc.Mapping[str, str]
            The record's configuration before the failed write, keyed without
            the ``branch.<name>.`` prefix.

        """
        ref = stack_records.base_ref_path(record.branch)
        with contextlib.suppress(GitCommandError):
            if expected_old:
                self.repo.git.update_ref(ref, expected_old, record.base)
            else:
                self.repo.git.update_ref("-d", ref, record.base)
        for key in stack_records.RecordKey:
            key_path = f"branch.{record.branch}.{key.value}"
            with contextlib.suppress(GitCommandError, stack_store.StackRecordError):
                self._unset_configuration(key_path)
            if key.value in previous:
                with contextlib.suppress(GitCommandError):
                    self.repo.git.config("--local", key_path, previous[key.value])

    def preserve_tip(self, branch: str, tip: str) -> None:
        """Write the tombstone ref for ``branch``, with a reflog to age it by.

        Parameters
        ----------
        branch : str
            Branch whose tip is preserved. The ref is written whether or not
            the branch has a record of its own.
        tip : str
            Commit the branch names now, which a surviving child reads as the
            parent head.

        Raises
        ------
        stack_store.StackRecordError
            If Git refuses the write. The caller must not delete the branch
            when this is raised: the tombstone is the only evidence of the tip
            that would survive the deletion.
        ValueError
            If the branch name would be unsafe in a ref path.

        """
        self._preserve_tip(branch, tip, expected_old=None)

    def _preserve_tip(
        self,
        branch: str,
        tip: str,
        *,
        expected_old: str | None,
    ) -> None:
        """Write ``branch``'s tombstone, optionally only if it still holds a value.

        The expected value is what lets a sweep delete only the generation of
        tombstone it classified: a sweep that found no tombstone when it read
        the orphan writes one only if none has appeared since, so a tombstone
        written after classification survives rather than being replaced by the
        older tip the sweep happened to read.

        Parameters
        ----------
        branch : str
            Branch whose tip is preserved.
        tip : str
            Commit to preserve.
        expected_old : str | None
            When given, the tombstone must currently hold this value, which
            ``""`` states as "must not exist". When ``None`` the write replaces
            whatever is there.

        Raises
        ------
        stack_store.StackRecordError
            If Git refuses the write, including a write whose expected-old value
            the tombstone no longer holds.
        ValueError
            If the branch name would be unsafe in a ref path.

        """
        ref = stack_records.tombstone_ref_path(branch)
        arguments = (
            ("--create-reflog", ref, tip)
            if expected_old is None
            else ("--create-reflog", ref, tip, expected_old)
        )
        try:
            self.repo.git.update_ref(*arguments)
        except GitCommandError as exc:
            detail = _git_failure(exc)
            msg = f"cannot write the tombstone for {branch!r}: {detail}"
            raise stack_store.StackRecordError(msg) from exc

    def clear_record(self, branch: str) -> None:
        """Remove the anchor ref and the configuration values, if present.

        Parameters
        ----------
        branch : str
            Branch whose live record is cleared. A branch that never had a
            record, and one whose deletion took the configuration with it, are
            both the state this call asks for rather than errors.

        Raises
        ------
        stack_store.StackRecordError
            If Git refuses the anchor deletion or a value's unset. A caller
            that has already deleted the branch reports this rather than
            reading it as a deletion that failed.
        ValueError
            If the branch name would be unsafe in a ref path.

        """
        self._delete_ref(stack_records.base_ref_path(branch))
        for key in stack_records.RecordKey:
            self._unset_configuration(f"branch.{branch}.{key.value}")

    def _retire_tombstone(self, branch: str) -> None:
        """Delete the tombstone of a branch that now has a live record.

        Deleting happens only after the record has been written, so a create
        that fails part way through leaves the tombstone in place rather than
        destroying the only evidence of the previous incarnation. A deletion
        Git refuses is raised as the write's own failure, which the create
        answers by taking its record back: the tombstone is the statement the
        branch cannot keep both of.
        """
        if self.tombstone(branch) is not None:
            self._delete_ref(stack_records.tombstone_ref_path(branch))

    def _delete_ref(self, ref: str) -> None:
        """Delete ``ref``, which is not an error when it does not exist.

        Raises
        ------
        stack_store.StackRecordError
            If Git refuses the deletion, with its own explanation. A caller
            that is prepared to leave the ref behind catches this rather than
            the Git error, because the deletion is asked for as part of a
            record write and its failure is that write's failure.

        """
        try:
            self.repo.git.update_ref("-d", ref)
        except GitCommandError as exc:
            msg = f"cannot delete {ref!r}: {_git_failure(exc)}"
            raise stack_store.StackRecordError(msg) from exc

    def _delete_ref_if_present(self, ref: str, *, expected_old: str) -> bool:
        """Delete ``ref`` only while it still holds ``expected_old``.

        A prune classifies tombstones by their age and then deletes them, and
        another operation can replace a tombstone with a fresher tip in between.
        Binding the deletion to the tip that was classified leaves the new
        tombstone alone: the tip it names would otherwise be lost, because the
        tombstone is its only record.

        Parameters
        ----------
        ref : str
            Full ref path to delete.
        expected_old : str
            Object ID the ref held when it was classified.

        Returns
        -------
        bool
            Whether this call deleted the ref. ``False`` means it was already
            gone or had been rewritten, and either is left as it is.

        Raises
        ------
        stack_store.StackRecordError
            If Git refuses the deletion for a reason other than the ref having
            moved or gone.

        """
        try:
            self.repo.git.update_ref("-d", ref, expected_old)
        except GitCommandError as exc:
            # A ref that moved or went exits with the same status an unusable
            # lock does, so Git's own words decide which refusal this is: the
            # tombstone is left alone only when Git says it is at another value.
            if _ref_moved(exc):
                return False
            msg = f"cannot delete {ref!r}: {_git_failure(exc)}"
            raise stack_store.StackRecordError(msg) from exc
        return True

    def _unset_configuration(self, key: str) -> None:
        """Unset every value of ``key``, which is not an error when it is unset.

        The reader's cached listing is discarded first, as it is for a write:
        an unset changes what a later read must answer, and the key being
        absent already is not the state a cached listing would report.

        Raises
        ------
        stack_store.StackRecordError
            If Git refuses the unset for any reason other than the key being
            absent, with its own explanation. The absent case is the state the
            call asks for, so an unset configuration is not reported.

        """
        self._forget_config_entries()
        try:
            self.repo.git.config("--local", "--unset-all", key)
        except GitCommandError as exc:
            if exc.status != _MISSING_CONFIG_KEY:
                msg = f"cannot unset {key!r}: {_git_failure(exc)}"
                raise stack_store.StackRecordError(msg) from exc
