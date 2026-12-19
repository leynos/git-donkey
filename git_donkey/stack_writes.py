"""Write stack records, anchors, and tombstones through Git.

This is the write half of the record store, and :mod:`git_donkey.stack_store`
is the read half: between them they are the only modules in the package that
touch a record's two artefacts, so no command builds a ref path, parses a
configuration value, or decides for itself which of two artefacts wins. The
format and its pure decisions live in :mod:`git_donkey.stack_records`.

A caller that only reads holds a
:class:`~git_donkey.stack_record_ports.StackRecordReader` and cannot write through it.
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
  finished. The reverse case is ``create``, which retires any primary
  tombstone still naming the branch, so no pair of artefacts ever describes
  one branch as both live and deleted (INV-10). A tip the new incarnation does
  not descend from is retained under its generation-qualified ref first, so
  children of the earlier incarnation keep the parent head they need.

See ``docs/stack-records.md`` for the contract these methods implement, and
``docs/adrs/adr-0005-shared-stack-records.md`` for why the record is shared.

Notes
-----
Every ref written here is written with ``--create-reflog``, because a ref
outside ``refs/heads/`` gets no reflog by default and a tombstone's age is read
from its own reflog.

"""

from __future__ import annotations

import collections.abc as cabc
import contextlib
import dataclasses
import typing as typ

from git import GitCommandError

from git_donkey import (
    stack_record_faults,
    stack_record_git,
    stack_record_ports,
    stack_record_sweep,
    stack_records,
    stack_store,
)

if typ.TYPE_CHECKING:
    from git import Repo

_MISSING_CONFIG_KEY: typ.Final = 5


class StackRecordWriter(stack_record_ports.StackRecordReader, typ.Protocol):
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

    def clear_orphan_record(self, branch: str) -> bool:
        """Clear ``branch``'s record only while the branch itself is still gone.

        A deletion and the clear that follows it are two operations, and a name
        that was deleted can be recreated between them. A clear that ran anyway
        would destroy the record the recreated branch had just written, leaving
        its anchor without values. The check is made under the record lock, so
        a create that runs beside it either completes before the check or waits
        for it.

        Returns
        -------
        bool
            Whether the record was cleared. ``False`` means the branch exists
            again, so the record that describes it was left alone.
        """

    def sweep(self, orphans: cabc.Sequence[str]) -> tuple[str, ...]:
        """Convert orphaned records into tombstones; return those salvageable."""

    def sweep_outcome(
        self, orphans: cabc.Sequence[str]
    ) -> stack_record_ports.SweepOutcome:
        """Sweep orphans and report rescued, cleared, and skipped names apart."""

    def prune(self, expire: str) -> tuple[str, ...]:
        """Delete tombstones older than ``expire``; return those deleted."""


def _grouped_values(
    entries: cabc.Sequence[tuple[str, str]],
) -> dict[str, tuple[str, ...]]:
    """Group repeated configuration entries while preserving their order."""
    grouped: dict[str, tuple[str, ...]] = {}
    for key, value in entries:
        grouped[key] = (*grouped.get(key, ()), value)
    return grouped


def _is_ancestor(repo: Repo, ancestor: str, descendant: str) -> bool:
    """Return whether Git can see ``ancestor`` in ``descendant``'s history.

    Only a zero status answers yes. An unanswered question is treated as no,
    because every caller uses the answer to decide whether an old tombstone may
    be replaced or retired; not proving that its tip is reachable from the new
    one therefore retains the evidence rather than discarding it.

    Returns
    -------
    bool
        ``True`` only when Git exited zero, proving ``ancestor`` is reachable
        from ``descendant``; any other status means it could not be proven.

    """
    status, _, _ = repo.git.merge_base(
        "--is-ancestor",
        "--end-of-options",
        ancestor,
        descendant,
        with_extended_output=True,
        with_exceptions=False,
    )
    return status == 0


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
        stack_record_ports.StackRecordConflictError
            If the branch already has a record, if the anchor ref appeared
            between the check and the write, or if the anchor cannot be
            created at that path at all, such as when ``<branch>/...`` already
            holds it (AXIOM-12). Nothing has been written in any of those
            cases.
        stack_record_ports.StackRecordError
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
        values = stack_record_git.record_values(record)
        with stack_record_faults.mutation_lock(self.repo):
            self._create_locked(record, values)

    def _create_locked(
        self,
        record: stack_records.StackRecord,
        values: cabc.Mapping[stack_record_git.RecordKey, str],
    ) -> None:
        """Write ``record`` with the record lock already held."""
        match self.read(record.branch):
            case stack_records.RecordAbsent():
                pass
            case _:
                msg = (
                    f"the branch {record.branch!r} already has a stack record; "
                    "an existing record is refreshed with its expected old value"
                )
                raise stack_record_ports.StackRecordConflictError(msg)
        # The anchor, the four values and the tombstone's retirement are one
        # commit boundary. A partial set of keys reads back as a malformed
        # record, the anchor is what makes the branch look recorded at all, and
        # a live record beside a tombstone describes one branch as both live and
        # deleted, so any failure among the three — including the Ctrl-C that
        # bypasses the store's own errors — takes back what this call wrote.
        # A conflict from the create-only anchor CAS left nothing of ours to
        # undo, so it is re-raised without touching a concurrent writer's ref.
        old_tip: str | None = None
        try:
            self._write_anchor(record, expected_old="")
            self._write_configuration(record, values)
            old_tip = self._tombstone_tip(record.branch)
            if old_tip is not None:
                self._retire_tombstone(record.branch, record.base, old_tip)
        except stack_record_ports.StackRecordConflictError:
            raise
        except (stack_record_ports.StackRecordError, KeyboardInterrupt):
            self._undo_write(record, expected_old="", previous={})
            if old_tip is not None:
                # Restore the tombstone only if no writer has replaced it.
                with contextlib.suppress(stack_record_ports.StackRecordError):
                    self._preserve_tip(record.branch, old_tip, expected_old="")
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
        stack_record_ports.StackRecordConflictError
            If the anchor ref does not hold ``expected_old``, or cannot be
            written at all. Nothing has been written in either case.
        stack_record_ports.StackRecordError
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
        values = stack_record_git.record_values(record)
        with stack_record_faults.mutation_lock(self.repo):
            self._refresh_locked(record, values, expected_old=expected_old)

    def _refresh_locked(
        self,
        record: stack_records.StackRecord,
        values: cabc.Mapping[stack_record_git.RecordKey, str],
        *,
        expected_old: str,
    ) -> None:
        """Update ``record`` with the record lock already held."""
        previous = self._branch_config(record.branch)
        # The anchor and the values are one commit boundary. A failed anchor
        # CAS changed nothing and must not undo a concurrent writer's record, so
        # that refusal is re-raised before the rollback handler.
        try:
            self._write_anchor(record, expected_old=expected_old)
            self._write_configuration(record, values)
        except stack_record_ports.StackRecordConflictError:
            raise
        except (stack_record_ports.StackRecordError, KeyboardInterrupt):
            # The record the caller found is put back rather than deleted, so a
            # refresh that fails part way through changes nothing at all. A
            # Ctrl-C is undone the same way and then re-raised, because it is
            # the process stopping rather than a refusal the caller can weigh.
            self._undo_write(record, expected_old=expected_old, previous=previous)
            raise

    def sweep(self, orphans: cabc.Sequence[str]) -> tuple[str, ...]:
        """Clear the records of branches that no longer exist.

        Parameters
        ----------
        orphans : cabc.Sequence[str]
            Branch names to clear, as reported by ``orphans``. Names without a
            record are ignored, so a caller may pass a stale list.

        Returns
        -------
        tuple[str, ...]
            The orphans whose recorded tip is now preserved in a tombstone, in
            the order they were supplied.

        Raises
        ------
        ValueError
            If a branch name would be unsafe in a ref path.

        """
        return stack_record_sweep.sweep(self, orphans)

    def sweep_outcome(
        self, orphans: cabc.Sequence[str]
    ) -> stack_record_ports.SweepOutcome:
        """Sweep orphans and report rescued, cleared, and skipped names apart.

        Parameters
        ----------
        orphans : collections.abc.Sequence[str]
            Branch names to clear, as reported by ``orphans``.

        Returns
        -------
        stack_record_ports.SweepOutcome
            The orphans whose tip is preserved, those cleared with no tip, and
            those left alone because their branch exists again.

        Raises
        ------
        ValueError
            If a branch name would be unsafe in a ref path.

        """
        return stack_record_sweep.sweep_outcome(self, orphans)

    def prune(self, expire: str) -> tuple[str, ...]:
        """Delete tombstones written before ``expire``.

        Parameters
        ----------
        expire : str
            A Git date expression, such as ``90.days.ago``.

        Returns
        -------
        tuple[str, ...]
            The branches whose tombstones were deleted, in sorted order.

        Raises
        ------
        ValueError
            If ``expire`` is empty or Git reports no cutoff for it.

        """
        return stack_record_sweep.prune(self, expire)

    def _write_anchor(
        self, record: stack_records.StackRecord, expected_old: str
    ) -> None:
        """Write the anchor ref, requiring ``expected_old`` to be its value."""
        ref = stack_record_git.base_ref_path(record.branch)
        try:
            self.repo.git.update_ref("--create-reflog", ref, record.base, expected_old)
        except GitCommandError as exc:
            detail = stack_record_faults.git_failure(exc)
            msg = f"cannot write the anchor for {record.branch!r}: {detail}"
            raise stack_record_ports.StackRecordConflictError(msg) from exc

    def _write_configuration(
        self,
        record: stack_records.StackRecord,
        values: cabc.Mapping[stack_record_git.RecordKey, str],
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
        stack_record_ports.StackRecordError
            If a value cannot be written, with Git's own explanation.

        """
        self._forget_config_entries()
        for key, value in values.items():
            try:
                self.repo.git.config(
                    "--local",
                    "--replace-all",
                    f"branch.{record.branch}.{key.value}",
                    value,
                )
            except GitCommandError as exc:
                msg = (
                    f"cannot write {key.value} for {record.branch!r}: "
                    f"{stack_record_faults.git_failure(exc)}"
                )
                raise stack_record_ports.StackRecordError(msg) from exc

    def _undo_write(
        self,
        record: stack_records.StackRecord,
        *,
        expected_old: str,
        previous: cabc.Mapping[str, str] | cabc.Sequence[tuple[str, str]],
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
        previous : cabc.Mapping[str, str] | cabc.Sequence[tuple[str, str]]
            The record's configuration before the failed write, keyed without
            the ``branch.<name>.`` prefix. Repeated values are restored in
            order.

        """
        ref = stack_record_git.base_ref_path(record.branch)
        with contextlib.suppress(GitCommandError):
            if expected_old:
                self.repo.git.update_ref(ref, expected_old, record.base)
            else:
                self.repo.git.update_ref("-d", ref, record.base)
        configured = (
            dict(previous)
            if isinstance(previous, cabc.Mapping)
            else _grouped_values(previous)
        )
        for key in stack_record_git.RecordKey:
            key_path = f"branch.{record.branch}.{key.value}"
            with contextlib.suppress(
                GitCommandError, stack_record_ports.StackRecordError
            ):
                self._unset_configuration(key_path)
            for value in configured.get(key.value, ()):
                with contextlib.suppress(GitCommandError):
                    self.repo.git.config("--local", "--add", key_path, value)

    def preserve_tip(self, branch: str, tip: str) -> None:
        """Write the tombstone ref for ``branch``, with a reflog to age it by.

        A tombstone already holding a tip that the new tip does not reach is
        retained under its generation-qualified ref before the primary ref is
        replaced, so children of the earlier incarnation keep the parent head
        they were stacked on.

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
        stack_record_ports.StackRecordError
            If Git refuses the write, or if an earlier tombstone cannot be
            retained before the primary ref is replaced. The caller must not
            delete the branch when this is raised: the tombstone is the only
            evidence of the tip that would survive the deletion.
        ValueError
            If the branch name would be unsafe in a ref path.

        Notes
        -----
            The record lock is held across the read, archive, and write, so a
            ``preserve_tip`` cannot replace a tombstone between a prune's age
            classification and its compare-and-swap deletion.

        """
        with stack_record_faults.mutation_lock(self.repo):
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

        When the write is unconditional and the primary tombstone holds a tip
        the new one does not reach, the old tip is first retained under its
        generation-qualified ref. A branch name can be reused, and an old
        child's boundary is still an ancestor of the old tip even when the new
        incarnation branched from the trunk.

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
        stack_record_ports.StackRecordError
            If Git refuses the write, including a write whose expected-old value
            the tombstone no longer holds, or if an earlier tombstone cannot be
            retained.
        ValueError
            If the branch name would be unsafe in a ref path.

        """
        ref = stack_record_git.tombstone_ref_path(branch)
        if expected_old is None:
            previous = self._tombstone_tip(branch)
            if previous is not None and not _is_ancestor(self.repo, previous, tip):
                self._archive_tombstone(branch, previous)
        arguments = (
            ("--create-reflog", ref, tip)
            if expected_old is None
            else ("--create-reflog", ref, tip, expected_old)
        )
        try:
            self.repo.git.update_ref(*arguments)
        except GitCommandError as exc:
            detail = stack_record_faults.git_failure(exc)
            msg = f"cannot write the tombstone for {branch!r}: {detail}"
            raise stack_record_ports.StackRecordError(msg) from exc

    def _archive_tombstone(self, branch: str, tip: str) -> None:
        """Retain an earlier tombstone tip under its generation-qualified ref.

        The ref is create-only: each generation has its own leaf named by the
        tip, so a concurrent writer that archived the same tip is already the
        desired state, while a failure to write a new one must stop the caller
        before it replaces the primary tombstone and loses the only evidence of
        the earlier incarnation.

        Raises
        ------
        stack_record_ports.StackRecordError
            If the generation ref cannot be created.
        ValueError
            If the branch name would be unsafe in a ref path, or ``tip`` is not
            a full object ID.

        """
        ref = stack_record_git.tombstone_generation_ref_path(branch, tip)
        try:
            if self._ref_value(ref) == tip:
                return
            self.repo.git.update_ref("--create-reflog", ref, tip, "")
        except GitCommandError as exc:
            try:
                if self._ref_value(ref) == tip:
                    return
            except GitCommandError:
                pass
            msg = (
                f"cannot preserve the earlier tombstone for {branch!r}: "
                f"{stack_record_faults.git_failure(exc)}"
            )
            raise stack_record_ports.StackRecordError(msg) from exc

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
        stack_record_ports.StackRecordError
            If Git refuses the anchor deletion or a value's unset. A caller
            that has already deleted the branch reports this rather than
            reading it as a deletion that failed.
        ValueError
            If the branch name would be unsafe in a ref path.

        """
        self._delete_ref(stack_record_git.base_ref_path(branch))
        for key in stack_record_git.RecordKey:
            self._unset_configuration(f"branch.{branch}.{key.value}")

    def clear_orphan_record(self, branch: str) -> bool:
        """Clear ``branch``'s record only while the branch itself is still gone.

        The record lock is held across the check and the clear, so a concurrent
        create cannot recreate the branch between them: it either finished
        before the check, in which case this call leaves its record alone, or it
        waits for the lock and sees nothing to refuse. Without the check a clear
        for a branch that had no record of its own — every parent created from
        the trunk — would unset the values a recreated branch had just written
        and leave its anchor behind them.

        Parameters
        ----------
        branch : str
            Branch whose orphaned record is cleared.

        Returns
        -------
        bool
            Whether the record was cleared. ``False`` means the branch exists
            again, so the record describing it was left as it is.

        Raises
        ------
        stack_record_ports.StackRecordError
            If the lock cannot be taken or Git refuses the clear. A caller that
            has already deleted the branch reports this rather than reading it
            as a deletion that failed.
        ValueError
            If the branch name would be unsafe in a ref path.

        """
        with stack_record_faults.mutation_lock(self.repo):
            if self.branch_tip(branch) is not None:
                return False
            self.clear_record(branch)
            return True

    def _tombstone_tip(self, branch: str) -> str | None:
        """Return the primary tombstone's tip, or ``None`` when none exists.

        Returns
        -------
        str | None
            The tip, or ``None`` when the branch has no tombstone.

        Raises
        ------
        stack_record_ports.StackRecordError
            If Git cannot read the tombstone.

        """
        ref = stack_record_git.tombstone_ref_path(branch)
        try:
            return self._ref_value(ref)
        except GitCommandError as exc:
            detail = stack_record_faults.git_failure(exc)
            msg = f"cannot read the tombstone for {branch!r}: {detail}"
            raise stack_record_ports.StackRecordError(msg) from exc

    def _retire_tombstone(self, branch: str, base: str, old_tip: str) -> None:
        """Retire the primary tombstone after its create's record is written.

        ``old_tip`` was read under the record lock. A tombstone that is not an
        ancestor of ``base`` is archived first. A Git refusal is the create's
        own failure, which takes its record back.

        Raises
        ------
        stack_record_ports.StackRecordError
            If Git cannot archive or delete the tombstone.

        """
        ref = stack_record_git.tombstone_ref_path(branch)
        if not _is_ancestor(self.repo, old_tip, base):
            self._archive_tombstone(branch, old_tip)
        self._delete_ref(ref, expected_old=old_tip)

    def _delete_ref(self, ref: str, *, expected_old: str | None = None) -> None:
        """Delete ``ref``, which is not an error when it does not exist.

        Raises
        ------
        stack_record_ports.StackRecordError
            If Git refuses the deletion, with its own explanation. A caller
            that is prepared to leave the ref behind catches this rather than
            the Git error, because the deletion is asked for as part of a
            record write and its failure is that write's failure.

        """
        arguments = ("-d", ref) if expected_old is None else ("-d", ref, expected_old)
        try:
            self.repo.git.update_ref(*arguments)
        except GitCommandError as exc:
            msg = f"cannot delete {ref!r}: {stack_record_faults.git_failure(exc)}"
            raise stack_record_ports.StackRecordError(msg) from exc

    def _unset_configuration(self, key: str) -> None:
        """Unset every value of ``key``, which is not an error when it is unset.

        The reader's cached listing is discarded first, as it is for a write:
        an unset changes what a later read must answer, and the key being
        absent already is not the state a cached listing would report.

        Raises
        ------
        stack_record_ports.StackRecordError
            If Git refuses the unset for any reason other than the key being
            absent, with its own explanation. The absent case is the state the
            call asks for, so an unset configuration is not reported.

        """
        self._forget_config_entries()
        try:
            self.repo.git.config("--local", "--unset-all", key)
        except GitCommandError as exc:
            if exc.status != _MISSING_CONFIG_KEY:
                msg = f"cannot unset {key!r}: {stack_record_faults.git_failure(exc)}"
                raise stack_record_ports.StackRecordError(msg) from exc
