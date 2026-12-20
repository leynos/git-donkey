"""Read the shared stack record through Git.

This is the read half of the record store, and
:mod:`git_donkey.stack_writes` is the write half: between them they are the
only modules in the package that touch a record's two artefacts, so no command
builds a ref path, parses a configuration value, or decides for itself which of
two artefacts wins. The format and its pure decisions live in
:mod:`git_donkey.stack_records`.

Reads and writes are separate protocols. :class:`StackRecordReader` covers the
three reads and is what ``git wheresat`` holds on its default path, where it
must not be able to write;
:class:`~git_donkey.stack_writes.StackRecordWriter` adds the five writes and is
constructed only by a caller that will write.

Two properties are maintained here rather than left to the callers.

- **Orphans are reported before they are swept.** ``orphans`` names every
  record whose branch has gone, which is what lets the sweep clear each one and
  no more: ``refs/stack-bases/<branch>`` and ``refs/heads/<branch>`` are
  created and destroyed together (INV-9). The branch in an anchor's path is
  percent-encoded to one component, so a record for ``release`` cannot block
  one for ``release/fix``; ``_refs_in`` decodes the component again, so every
  caller still sees the branch's own name.
- **The retention window is validated before it is applied.** ``expiry`` reads
  ``stack.tombstoneExpire`` and refuses one that is empty or that names no past
  instant, because Git's date grammar reads an expression it cannot parse as
  *now* and a window of no length prunes every tombstone in the repository.

Configuration is read through ``git config --local --list -z``, once per
orphan-processing operation rather than once per branch it is asked about, and
the listing is discarded by any write and at the start of the next operation,
so a caller never reads a value a change has already overtaken. Git itself
quotes a hierarchical branch name in the subsection and returns variable names
in the lower case it reads them in (AXIOM-13). A tombstone's age
is read from its own reflog, which is why
:mod:`git_donkey.stack_writes` passes ``--create-reflog``: a ref outside
``refs/heads/`` gets no reflog by default. A tombstone whose age cannot be read
is retained rather than guessed at, so the failure mode is a ref that outlives
its retention window, never a prematurely forgotten parent. Git's own
``gc.reflogExpire`` may eventually expire that entry, and the tombstone is then
kept for good.

See ``docs/stack-records.md`` for the contract these methods implement, and
``docs/adrs/adr-0005-shared-stack-records.md`` for why the record is shared.

"""

from __future__ import annotations

import contextlib
import dataclasses
import re
import time
import typing as typ

from git import GitCommandError, Repo

from git_donkey import (
    stack_record_faults,
    stack_record_git,
    stack_record_ports,
    stack_record_sweep,
    stack_records,
)
from git_donkey._constants import REF_NAME_FORMAT

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_ENTRY_SEPARATOR: typ.Final = "\0"
_ABSENT_CONFIG_KEY: typ.Final = 1
_UNKNOWN_REVISION: typ.Final = 128
"""What Git exits with when a revision it was handed does not resolve."""
_REF_AND_COMMIT_FORMAT: typ.Final = "--format=%(refname) %(objectname)"
"""What a one-ref lookup asks for, so the answer can be checked against its name."""
TOMBSTONE_EXPIRE_KEY: typ.Final = "stack.tombstoneExpire"
"""Repository-local key naming how long a tombstone is kept."""
_RECORD_BRANCH_KEY: typ.Final = re.compile(r"^branch\.(?P<branch>.+)\.(?P<key>[^.]+)$")
_RELOG_ENTRY_TIME: typ.Final = re.compile(r"@\{(?P<timestamp>\d+)\}$")
_RECORD_KEY_NAMES: typ.Final = frozenset(
    key.value for key in stack_record_git.RecordKey
)


@dataclasses.dataclass(frozen=True, slots=True)
class GitStackRecordClock:
    """The default Git-backed clock and date-expression cutoff for expiry.

    Parameters
    ----------
    repo : Repo
        Repository Git is asked to parse date expressions against.

    """

    repo: Repo
    now_clock: typ.Callable[[], float] = time.time

    def now(self) -> int:
        """Return the host clock's current instant in seconds since the epoch."""
        return int(self.now_clock())

    def cutoff(self, expire: str) -> int:
        """Return the instant Git's date grammar reads ``expire`` as."""
        if not expire.strip():
            msg = "a tombstone expiry must not be empty"
            raise ValueError(msg)
        output = self.repo.git.rev_parse(f"--since={expire}")
        _, separator, value = str(output).partition("=")
        if not separator or not value.isdigit():
            msg = f"git reported no expiry cutoff for {expire!r}"
            raise ValueError(msg)
        return int(value)


@dataclasses.dataclass(frozen=True, slots=True)
class GitStackRecordReader:
    """Git-backed reads of stack records, anchors, and tombstones.

    Parameters
    ----------
    repo : Repo
        Repository holding the configuration and the refs.
    clock : stack_record_ports.StackRecordClock | None, optional
        Time source used for tombstone expiry. ``None`` uses the Git-backed
        default, which reads the host clock and parses expiry expressions with
        Git's date grammar.

    """

    repo: Repo
    clock: stack_record_ports.StackRecordClock | None = None
    _configuration: tuple[tuple[str, str], ...] | None = dataclasses.field(
        default=None, init=False, repr=False, compare=False
    )

    def read(self, branch: str) -> stack_records.RecordResult:
        """Return the record for ``branch``, or why it cannot be read.

        Parameters
        ----------
        branch : str
            Branch to read. It need not exist: a record whose branch has gone
            is reported as orphaned rather than as an absent record.

        Returns
        -------
        stack_records.RecordResult
            The reconciliation of the branch's configuration with its anchor
            ref.

        Raises
        ------
        stack_record_ports.StackRecordError
            If Git cannot read a ref or configuration needed by the record.
        ValueError
            If the branch name would be unsafe in a ref path.

        """
        try:
            anchor = self._ref_value(stack_record_git.base_ref_path(branch))
            with self._one_configuration_listing():
                fields = stack_record_git.record_fields(self._branch_config(branch))
                return stack_records.reconcile(
                    branch,
                    fields,
                    anchor,
                    branch_exists=self._branch_exists(branch),
                )
        except GitCommandError as exc:
            detail = stack_record_faults.git_failure(exc)
            message = f"cannot read the stack record for {branch!r}: {detail}"
            raise stack_record_ports.StackRecordError(message) from exc

    @staticmethod
    def anchor_ref(branch: str) -> stack_record_ports.RefName:
        """Return the opaque ref identifier of ``branch``'s anchor.

        Parameters
        ----------
        branch : str
            Branch whose anchor ref identifier is wanted.

        Returns
        -------
        stack_record_ports.RefName
            The anchor ref identifier.

        Raises
        ------
        ValueError
            If the branch name would be unsafe in a ref path.

        """
        return stack_record_ports.RefName(stack_record_git.base_ref_path(branch))

    def anchor(self, branch: str) -> str | None:
        """Return the commit ``branch``'s anchor ref names, if it has one.

        Parameters
        ----------
        branch : str
            Branch whose anchor is wanted.

        Returns
        -------
        str | None
            The commit at ``refs/stack-bases/<branch>``, or ``None`` when that
            ref does not exist.

        Raises
        ------
        stack_record_ports.StackRecordError
            If Git cannot read the anchor ref.
        ValueError
            If the branch name would be unsafe in a ref path.

        """
        try:
            return self._ref_value(stack_record_git.base_ref_path(branch))
        except GitCommandError as exc:
            detail = stack_record_faults.git_failure(exc)
            message = f"cannot read the anchor for {branch!r}: {detail}"
            raise stack_record_ports.StackRecordError(message) from exc

    def tombstone(self, branch: str) -> str | None:
        """Return the tip preserved for ``branch``, or ``None`` when unrecorded.

        Parameters
        ----------
        branch : str
            Branch whose tombstone is wanted, whether or not it still exists.

        Returns
        -------
        str | None
            The commit the tombstone ref names, or ``None`` when the branch has
            no tombstone.

        Raises
        ------
        ValueError
            If the branch name would be unsafe in a ref path.

        """
        return self._ref_value(stack_record_git.tombstone_ref_path(branch))

    def tombstones(
        self, branch: str
    ) -> tuple[tuple[stack_record_ports.RefName, str], ...]:
        """Return every preserved tip for ``branch``, with the ref naming it.

        The primary tombstone is first when it exists, followed by earlier
        incarnations retained under generation-qualified refs in the order
        their refs list. A Git failure while enumerating them is reported as
        the store's error rather than as an absence, because a question that
        could not be put is not the answer that no tombstone exists (INV-5).

        Parameters
        ----------
        branch : str
            Branch whose preserved tips are wanted.

        Returns
        -------
        tuple[tuple[stack_record_ports.RefName, str], ...]
            Each tombstone as ``(ref, commit)``, with ``ref`` the adapter's
            opaque identifier.

        Raises
        ------
        stack_record_ports.StackRecordError
            If Git cannot list or read the tombstones.
        ValueError
            If the branch name would be unsafe in a ref path.

        """
        primary_ref = stack_record_git.tombstone_ref_path(branch)
        try:
            primary = self._ref_value(primary_ref)
            generations = self._generation_tombstones(branch)
        except GitCommandError as exc:
            detail = stack_record_faults.git_failure(exc)
            msg = f"cannot read the tombstones for {branch!r}: {detail}"
            raise stack_record_ports.StackRecordError(msg) from exc
        entries = []
        if primary is not None:
            entries.append((stack_record_ports.RefName(primary_ref), primary))
        entries.extend(
            (stack_record_ports.RefName(ref), commit) for ref, commit in generations
        )
        return tuple(entries)

    def _generation_tombstones(self, branch: str) -> tuple[tuple[str, str], ...]:
        """Return the generation-qualified tombstones for ``branch``."""
        prefix = (
            f"{stack_record_git.TOMBSTONE_GENERATIONS_NAMESPACE}/"
            f"{stack_record_git.encode_ref_component(branch)}/"
        )
        output = self.repo.git.for_each_ref(_REF_AND_COMMIT_FORMAT, prefix)
        entries = []
        for line in str(output).split("\n"):
            name, _, commit = line.partition(" ")
            if not name.startswith(prefix) or "/" in name[len(prefix) :]:
                continue
            entries.append((name, commit.strip()))
        return tuple(sorted(entries))

    def orphans(self) -> tuple[str, ...]:
        """Return branches with a record and no branch, in sorted order.

        Every name here violates INV-9: a record outlived the branch it
        describes, so the record namespace is no longer a subset of the branch
        namespace. Both artefacts are considered, because a record can survive
        in either one alone.

        Returns
        -------
        tuple[str, ...]
            Branch names with a record and no ``refs/heads/<branch>``.

        """
        with self._one_configuration_listing():
            names = set(self._recorded_branches())
            names.update(self._anchored_branches())
            return tuple(
                sorted(name for name in names if not self._branch_exists(name))
            )

    def branch_tip(self, branch: str) -> str | None:
        """Return the commit ``branch`` names now, or ``None`` when it is gone.

        This is the tip a caller preserves before deleting the branch, read
        from the branch itself rather than from any record of it, because the
        record describes a boundary and the tombstone must name a commit.

        The name is validated before the ref is built, because the ref is
        assembled from it: a name Git would read as an option or as an
        expression about some other commit is refused here rather than handed
        to the read, so a caller either gets a commit or a refusal.

        Parameters
        ----------
        branch : str
            Local branch whose tip is wanted.

        Returns
        -------
        str | None
            The commit ``refs/heads/<branch>`` names, or ``None`` when the
            branch does not exist.

        Raises
        ------
        ValueError
            If the branch name would be unsafe in a ref path.

        """
        return self._ref_value(
            f"refs/heads/{stack_record_git.validate_ref_component(branch)}"
        )

    def rescuable(self, orphans: cabc.Sequence[str]) -> tuple[str, ...]:
        """Return the orphans whose recorded tip is still readable.

        Parameters
        ----------
        orphans : cabc.Sequence[str]
            Branch names to classify, as reported by ``orphans``. Names
            without a record are ignored, so a caller may pass a stale list.

        Returns
        -------
        tuple[str, ...]
            The orphans a sweep would preserve a tip for, in the order they
            were supplied. The rest are cleared by a sweep all the same: their
            record did not survive the deletion that orphaned them, so there is
            no tip left to preserve and none is invented.

        """
        with self._one_configuration_listing():
            return tuple(
                branch for branch in orphans if self._orphan_tip(branch) is not None
            )

    def preview_outcome(
        self, orphans: cabc.Sequence[str]
    ) -> stack_record_ports.SweepOutcome:
        """Classify orphans as a sweep would, without writing anything.

        Parameters
        ----------
        orphans : cabc.Sequence[str]
            Branch names to classify, as reported by ``orphans``.

        Returns
        -------
        stack_record_ports.SweepOutcome
            The orphans whose recorded tip a sweep would preserve, those it
            would clear with no tip to preserve, and no skipped names because
            the mutation-time branch recheck belongs to the sweep itself.

        Raises
        ------
        ValueError
            If a branch name would be unsafe in a ref path.

        """
        return stack_record_sweep.preview_outcome(self, orphans)

    def expired(self, expire: str) -> tuple[str, ...]:
        """Return the tombstones written before ``expire``, in sorted order.

        A tombstone whose age cannot be read is not among them: an unreadable
        timestamp shortens no parent's life, so it is retained rather than
        guessed at.

        Parameters
        ----------
        expire : str
            A Git date expression, such as ``90.days.ago``.

        Returns
        -------
        tuple[str, ...]
            The branches whose tombstones are older than ``expire``.

        Raises
        ------
        ValueError
            If ``expire`` is empty or Git reports no cutoff for it.

        """
        return tuple(
            sorted({branch for branch, _, _ in self._expired_generations(expire)})
        )

    def _expired_generations(self, expire: str) -> tuple[tuple[str, str, str], ...]:
        """Return each expired tombstone as its branch, ref, and tip.

        The tip is the generation that was classified. A tombstone rewritten
        after it was read holds a different tip, so returning the ref and tip
        as well lets a prune delete only the tombstone it aged rather than
        whatever tombstone now has that name.

        Returns
        -------
        tuple[tuple[str, str, str], ...]
            Each expired tombstone's branch name, ref path, and the tip its
            ref held when it was read.
        """
        cutoff = self._clock_port().cutoff(expire)
        stale: list[tuple[str, str, str]] = []
        for branch, ref, tip in self._tombstone_generations():
            timestamp = self._tombstone_timestamp(ref)
            if timestamp is not None and timestamp < cutoff:
                stale.append((branch, ref, tip))
        return tuple(stale)

    def _tombstone_generations(self) -> cabc.Iterator[tuple[str, str, str]]:
        """Yield every tombstone's branch, exact ref, and tip."""
        for branch in self._tombstoned_branches():
            ref = stack_record_git.tombstone_ref_path(branch)
            tip = self._ref_value(ref)
            if tip is not None:
                yield branch, ref, tip
        for branch, ref, tip in self._all_generation_tombstones():
            yield branch, ref, tip

    def _all_generation_tombstones(self) -> cabc.Iterator[tuple[str, str, str]]:
        """Yield every generation-qualified tombstone's branch, ref, and tip."""
        prefix = f"{stack_record_git.TOMBSTONE_GENERATIONS_NAMESPACE}/"
        output = self.repo.git.for_each_ref(_REF_AND_COMMIT_FORMAT, prefix)
        for line in str(output).split("\n"):
            name, _, commit = line.partition(" ")
            if not name.startswith(prefix):
                continue
            encoded, separator, _tip_component = name[len(prefix) :].partition("/")
            if not separator:
                continue
            yield stack_record_git.decode_ref_component(encoded), name, commit.strip()

    def expiry(self) -> str:
        """Return the configured retention window for tombstones.

        Git reads a date expression it cannot parse as *now*, and a window of
        no length prunes every tombstone in the repository. The window is
        therefore measured before it is used: the clock port supplies the
        current instant and the cutoff the configured expression names, so a
        window that is not strictly in the past is refused rather than
        applied. A partially parsable expression is read by Git as its
        parsable prefix and cannot be detected here; the caller reports the
        window it used, which is the mitigation for that case.

        Returns
        -------
        str
            The configured window, or ``DEFAULT_TOMBSTONE_EXPIRE`` when the
            key is unset.

        Raises
        ------
        ValueError
            If the configured window is empty or names no cutoff, or if the
            instant it names is now or later.

        """
        expire = self._configured_expire()
        if not expire.strip():
            msg = (
                f"the configured {TOMBSTONE_EXPIRE_KEY} is empty: a retention "
                "window is required, and every window read from an empty value "
                "would prune every tombstone"
            )
            raise ValueError(msg)
        clock = self._clock_port()
        now = clock.now()
        cutoff = clock.cutoff(expire)
        if cutoff >= now:
            msg = (
                f"the configured {TOMBSTONE_EXPIRE_KEY} ({expire!r}) names no "
                "past instant: Git reads an expression it cannot parse as now, "
                "which would prune every tombstone in the repository"
            )
            raise ValueError(msg)
        return expire

    @contextlib.contextmanager
    def _one_configuration_listing(self) -> cabc.Generator[None]:
        """Hold one local-configuration listing for the duration of one read.

        The listing is the repository's whole configuration, so an operation
        that asks about every orphan it holds — a rescuable report, a sweep —
        would otherwise start a Git process for each name it was handed. It is
        taken again for each operation rather than kept beside the repository,
        because this class is not the only writer of the configuration it
        reads: a user's ``git config``, another process, and another instance
        of this class all change it, and the next operation must see that.

        Yields
        ------
        None
            The listing is held, and no value is yielded for it.

        """
        self._forget_config_entries()
        try:
            yield
        finally:
            self._forget_config_entries()

    def _config_entries(self) -> tuple[tuple[str, str], ...]:
        """Return every key and value in the repository's local configuration.

        The listing is read once per operation and reused within it, so a
        caller that asks about every orphan it holds asks Git once rather than
        once per orphan. It is answered from a listing taken since the last
        time one was discarded.

        Returns
        -------
        tuple[tuple[str, str], ...]
            Every configured key with its value, as Git reports them.

        """
        entries = self._configuration
        if entries is None:
            entries = self._read_config_entries()
            object.__setattr__(self, "_configuration", entries)
        return entries

    def _read_config_entries(self) -> tuple[tuple[str, str], ...]:
        """Read the repository's local configuration as Git reports it."""
        output = self.repo.git.config("--local", "--list", "-z")
        entries = []
        for entry in output.split(_ENTRY_SEPARATOR):
            key, separator, value = entry.partition("\n")
            if entry and separator:
                entries.append((key, value))
        return tuple(entries)

    def _forget_config_entries(self) -> None:
        """Discard the held listing, so the next read takes a fresh one.

        A writer calls this before the first value it changes, and an operation
        discards the listing it held on the way out, so no answer is served
        from a listing that a write here, or a change no write here made, has
        already overtaken.
        """
        object.__setattr__(self, "_configuration", None)

    def _branch_config(self, branch: str) -> tuple[tuple[str, str], ...]:
        """Return every configured entry for ``branch``, without its prefix.

        A Git configuration key can be repeated. The listing keeps every
        occurrence so the record decoder can report disagreeing values instead
        of silently keeping only the last one.

        Returns
        -------
        tuple[tuple[str, str], ...]
            Every configured key with its value, with the branch prefix removed.

        """
        prefix = f"branch.{branch}."
        return tuple(
            (key[len(prefix) :], value)
            for key, value in self._config_entries()
            if key.startswith(prefix)
        )

    def _recorded_branches(self) -> cabc.Iterator[str]:
        """Yield branches whose configuration holds a record key.

        A configuration key is a branch name only by convention, so a section
        whose name Git refuses as a ref path component is not a branch and has
        no record to sweep. A name that parses but cannot be a ref path is
        skipped rather than reported: the anchor namespace could never hold
        anything for it.

        Yields
        ------
        str
            Branch name holding at least one record key.

        """
        for key, _ in self._config_entries():
            match = _RECORD_BRANCH_KEY.match(key)
            if match is None or match.group("key") not in _RECORD_KEY_NAMES:
                continue
            branch = match.group("branch")
            try:
                stack_record_git.validate_ref_component(branch)
            except ValueError:
                continue
            yield branch

    def _anchored_branches(self) -> cabc.Iterator[str]:
        """Yield branches whose anchor ref exists."""
        yield from self._refs_in(stack_record_git.BASE_NAMESPACE)

    def _tombstoned_branches(self) -> cabc.Iterator[str]:
        """Yield branches whose tombstone ref exists."""
        yield from self._refs_in(stack_record_git.TOMBSTONE_NAMESPACE)

    def _refs_in(self, namespace: str) -> cabc.Iterator[str]:
        r"""Yield the branch names recorded under ``namespace``.

        The listing is split on ``"\n"`` alone, because a ref name may hold
        U+2028 and ``str.splitlines`` would break on it: a branch named
        ``old<U+2028>topic`` would be read as ``old`` and the rest of the name
        lost, so its record would survive as an orphan the sweep never sees.

        The component below ``namespace`` is percent-encoded, because the
        branch's own slashes would otherwise mirror into the ref path and let
        a ref and a ref directory collide. It is decoded here so every caller
        sees the branch name the namespace was written for, not its encoding.

        Parameters
        ----------
        namespace : str
            Ref namespace to list, such as ``refs/stack-bases``.

        Yields
        ------
        str
            Branch name of each ref under ``namespace``.

        """
        prefix = f"{namespace}/"
        output = self.repo.git.for_each_ref(REF_NAME_FORMAT, prefix)
        for line in output.split("\n"):
            if line.startswith(prefix):
                yield stack_record_git.decode_ref_component(line[len(prefix) :])

    def _ref_value(self, ref: str) -> str | None:
        """Return the commit the exact ref ``ref`` names, or ``None`` when absent.

        The lookup is exact rather than a revision resolution. ``rev-parse
        --verify refs/heads/child`` resolves a tag literally named
        ``refs/tags/refs/heads/child`` when the branch is absent, which would
        make a record whose branch has gone look live and leave its anchor
        unswept; it would also let the anchor and tombstone readers substitute a
        similarly named ref. ``show-ref --verify`` is exact but exits non-zero
        for an absent ref as well as for a Git that could not read the
        repository, so the two cannot be told apart by its status.
        ``for-each-ref`` exits zero with no output when the ref is not there,
        which is how this asks, but the pattern it is given is a prefix: it also
        lists every ref *below* that name, so ``refs/heads/child`` would answer
        with ``refs/heads/child/sub`` once ``child`` had gone. The name Git
        reports is therefore compared with the one asked for, and a line that
        merely starts with it is not this ref.

        Parameters
        ----------
        ref : str
            Full ref path.

        Returns
        -------
        str | None
            The commit the ref names, or ``None`` when no ref of that exact name
            exists.

        """
        output = self.repo.git.for_each_ref(_REF_AND_COMMIT_FORMAT, ref)
        for line in str(output).split("\n"):
            # Git forbids a space in a ref name, so the two columns cannot be
            # confused for one another.
            name, _, commit = line.partition(" ")
            if name == ref:
                return commit.strip()
        return None

    def _branch_exists(self, branch: str) -> bool:
        """Return whether ``refs/heads/<branch>`` exists."""
        return self.branch_tip(branch) is not None

    def _orphan_tip(self, branch: str) -> str | None:
        """Return the tip ``branch``'s orphaned record still carries, if any."""
        config = self._branch_config(branch)
        anchor = self._ref_value(stack_record_git.base_ref_path(branch))
        if not config and anchor is None:
            return None
        # Reconciliation is asked as though the branch still existed, because
        # the orphan state is the caller's list and what the sweep wants here
        # is the parsed record, not the orphan report.
        fields = stack_record_git.record_fields(config)
        result = stack_records.reconcile(branch, fields, anchor, branch_exists=True)
        match result:
            case stack_records.StackRecord(recorded_from=tip):
                return tip
        return None

    def _configured_expire(self) -> str:
        """Return the retention window as configured, or the default."""
        try:
            value = self.repo.git.config("--local", "--get", TOMBSTONE_EXPIRE_KEY)
        except GitCommandError as exc:
            if exc.status == _ABSENT_CONFIG_KEY:
                return stack_records.DEFAULT_TOMBSTONE_EXPIRE
            raise
        return str(value).strip()

    def _clock_port(self) -> stack_record_ports.StackRecordClock:
        """Return the injected clock, or the Git-backed default."""
        return self.clock if self.clock is not None else GitStackRecordClock(self.repo)

    def _tombstone_timestamp(self, ref: str) -> int | None:
        """Return when the tombstone named by ``ref`` was written, if readable.

        Parameters
        ----------
        ref : str
            Full tombstone ref path whose age is read, whether primary or
            generation-qualified.

        Returns
        -------
        int | None
            When it was written, or ``None`` when its reflog could not be read.

        Raises
        ------
        GitCommandError
            If Git refused the read with a status other than 128, which is what
            it exits with when it cannot resolve the ref it was handed.

        """
        try:
            output = self.repo.git.reflog(
                "show", "--date=unix", "--format=%gd", "-1", ref
            )
        except GitCommandError as exc:
            if exc.status == _UNKNOWN_REVISION:
                return None
            raise
        match = _RELOG_ENTRY_TIME.search(output)
        return int(match.group("timestamp")) if match is not None else None
