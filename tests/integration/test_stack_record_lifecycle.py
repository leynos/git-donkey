"""The record lifecycle as a state machine, checked against a real repository.

INV-10 is the one requirement in this work whose correctness depends on the
*history* of operations rather than on a single input: ``git donkey``,
``git plonk``, and ``git wheresat --record`` all write the same artefacts, and
any of them can be interrupted, refused, or preceded by a name that was
deleted yesterday. Enumerating those interleavings by hand would miss exactly
the ones that matter, so the sequences are generated instead.

Every step is checked against Git itself rather than against the machine's
bookkeeping: one ``for-each-ref`` and one ``config --list`` are read into a
snapshot, and the snapshot is reconciled with the store's own pure
reconciliation. Two claims are made after every step.

- INV-10: each branch name is in exactly one of the three states — no record,
  a live record, or a tombstone — and a state that is neither is reported as
  malformed rather than silently read as one of them.
- INV-9: the records whose branch has gone are exactly the orphans the store
  reports. A deletion through plain Git leaves one behind until the sweep runs,
  so the invariant is stated as "the store knows about every violation" rather
  than "there are no violations"; the sweep then asserts the empty set.

Two bundles rather than one hold the branches the machine created: membership
of ``_unrecorded`` means "has no record yet" and of ``_recorded`` means "has
one". Choosing a branch to refresh from the second bundle is what makes the
rule exact — a precondition cannot see the argument a rule was drawn with, so
a single bundle would leave a rule enabled whose argument it must then ignore,
and a refresh would be reported as reached without having run. The run requires
each of a tombstone, a refresh, and an orphan to have been reached for the same
reason: a generator that stopped exercising the lifecycle would otherwise pass
quietly. Those three are reached by the ``start`` rule before the first step is
generated, because the generator does not reach them reliably and cannot be
made to; that rule carries the measurements. The negative control in the last
test shows the exclusivity check rejecting the state a leaky create would leave
behind.

Marked with a longer timeout than the suite default because the generated
sequences run thousands of Git subprocesses.
"""

from __future__ import annotations

import dataclasses
import tempfile
import typing as typ
from pathlib import Path

import pytest
from git import GitCommandError, Repo
from hypothesis import settings
from hypothesis.stateful import (
    Bundle,
    RuleBasedStateMachine,
    consumes,
    initialize,
    precondition,
    rule,
    run_state_machine_as_test,
)

from git_donkey import (
    stack_record_git,
    stack_record_ports,
    stack_records,
    stack_writes,
)
from tests import git_repo_helpers
from tests.unit.stack_store_helpers import fixed_refresh_clock

pytestmark = pytest.mark.timeout(240)

_TRUNK = "main"
_NAMES: typ.Final = ("parent", "child", "feature/nested")

# A pull-request parent, so the generated records exercise the ``v1:pr:`` form
# that ``git wheresat --record`` writes rather than the branch form that birth
# writes; the two renderers share a parser that must accept both.
_PARENT = stack_records.StackParent(
    branch=None,
    pull_request=stack_records.PullRequestIdentity(
        repository="owner/repository", number=1
    ),
)

_RECORD_SUFFIXES: typ.Final = frozenset(key.value for key in stack_record_git.RecordKey)

# The evidence kind and the retention expression the commands themselves pass,
# so a change to either is a change to what this module exercises.
_REFRESH_EVIDENCE: typ.Final = stack_records.EVIDENCE_REFRESHED
_EXPIRE: typ.Final = stack_records.DEFAULT_TOMBSTONE_EXPIRE

_unrecorded = Bundle("unrecorded")
_recorded = Bundle("recorded")

# What the run must reach before the invariants it checks count for anything: a
# tombstone, a refresh, and a record outliving its branch. The ``start`` rule
# reaches them before generating a step, so the requirement is met without
# asking the sampler for it — see that rule for why asking does not work.
_REQUIRED: typ.Final = frozenset({"tombstone", "refresh", "orphan"})


@dataclasses.dataclass(slots=True)
class _Branch:
    """A branch the machine created, and what it knows about it.

    A mutable holder rather than a name, because ``git branch -m`` changes the
    name the same branch is known by while the generated sequence still refers
    to it; a bundle of names would hold a stale one from then on.

    Parameters
    ----------
    name : str
        Name the branch currently has.
    base : str
        Exclusive replay boundary the branch was created from.
    tip : str
        Commit the branch currently names.

    """

    name: str
    base: str
    tip: str


@dataclasses.dataclass(frozen=True, slots=True)
class _Snapshot:
    """What the record artefacts said when Git was last read.

    Parameters
    ----------
    branches : frozenset[str]
        Names in ``refs/heads``.
    anchors : dict[str, str]
        Branch to the commit in ``refs/stack-bases``.
    tombstones : dict[str, str]
        Branch to the commit in ``refs/stack-tombstones``.
    sections : dict[str, dict[str, str]]
        Branch to its own configuration section.

    """

    branches: frozenset[str]
    anchors: dict[str, str]
    tombstones: dict[str, str]
    sections: dict[str, dict[str, str]]

    @classmethod
    def read(cls, repo: Repo) -> _Snapshot:
        """Read every artefact the record is split across, in two calls."""
        refs = {}
        namespaces = (
            stack_record_git.BASE_NAMESPACE,
            stack_record_git.TOMBSTONE_NAMESPACE,
            "refs/heads",
        )
        # Split on LF alone: a ref name may hold U+2028, which ``splitlines``
        # would also break on and thereby truncate the name.
        for line in repo.git.for_each_ref(
            "--format=%(refname) %(objectname)", *namespaces
        ).split("\n"):
            ref, _, value = line.partition(" ")
            refs[ref] = value
        return cls(
            branches=frozenset(_under(refs, "refs/heads")),
            anchors=_under(refs, stack_record_git.BASE_NAMESPACE),
            tombstones=_under(refs, stack_record_git.TOMBSTONE_NAMESPACE),
            sections=_sections(repo),
        )


def _under(refs: dict[str, str], namespace: str) -> dict[str, str]:
    """Return the refs under ``namespace``, keyed by the branch name below it.

    The name below the namespace is percent-encoded, so it is decoded here:
    the snapshot is reconciled against branch names, which is what the
    configuration sections and ``refs/heads`` are keyed by.

    Parameters
    ----------
    refs : dict[str, str]
        Each ref's full path mapped to the commit it names.
    namespace : str
        Ref namespace whose refs are wanted.

    Returns
    -------
    dict[str, str]
        Each ref under ``namespace``, keyed by the branch name it encodes.
    """
    prefix = f"{namespace}/"
    return {
        stack_record_git.decode_ref_component(ref[len(prefix) :]): value
        for ref, value in refs.items()
        if ref.startswith(prefix)
    }


def _sections(repo: Repo) -> dict[str, dict[str, str]]:
    """Return each branch's own configuration section, read from Git."""
    sections: dict[str, dict[str, str]] = {}
    for entry in repo.git.config("--local", "--list", "-z").split("\0"):
        key, separator, value = entry.partition("\n")
        if not separator or not key.startswith("branch."):
            continue
        branch, _, variable = key[len("branch.") :].rpartition(".")
        if variable in _RECORD_SUFFIXES:
            sections.setdefault(branch, {})[variable] = value
    return sections


def _identified_names(snapshot: _Snapshot) -> set[str]:
    """Return every branch name the artefacts mention, record or anchor."""
    return set(snapshot.sections) | set(snapshot.anchors)


def _assert_exclusive(snapshot: _Snapshot, name: str) -> None:
    """Assert that ``name`` is in exactly one of INV-10's three states.

    The states are: no record, a live record, or a tombstone. A live record
    never stands beside a tombstone for the same name, a record is never used
    for a branch that has gone, and anything half-written is reported as
    malformed rather than read as a record.

    Parameters
    ----------
    snapshot : _Snapshot
        The artefacts, as last read from Git.
    name : str
        Branch name to check.

    """
    exists = name in snapshot.branches
    fields = stack_record_git.record_fields(snapshot.sections.get(name, {}))
    record = stack_records.reconcile(
        name,
        fields,
        snapshot.anchors.get(name),
        branch_exists=exists,
    )
    tombstone = snapshot.tombstones.get(name)
    match record:
        case stack_records.StackRecord():
            assert exists, f"{name!r} has a record although the branch has gone"
            assert tombstone is None, (
                f"{name!r} has a live record and a tombstone at the same time"
            )
        case stack_records.RecordOrphaned():
            assert not exists, f"{name!r} is reported orphaned although it exists"
        case stack_records.RecordMalformed():
            assert exists, (
                f"{name!r} is reported malformed although the branch has gone, "
                "which is an orphan rather than a half-record"
            )


class _Lifecycle(RuleBasedStateMachine):
    """Sequences of the record lifecycle's operations over up to three branches.

    Each rule is one operation a user or another command performs, and the
    machine keeps only the bookkeeping the operations themselves cannot answer:
    which branch objects exist, and what the store last observed about them.
    Everything else is read back from Git and reconciled after every step.
    """

    # Every operation the run reached, which the test requires classes of.
    reached: typ.ClassVar[set[str]] = set()

    # Assigned by ``__init__`` and refreshed by every ``_settle``, which runs
    # at the end of every rule: between one step's end and the next step's
    # preconditions, nothing has touched the repository.
    _observed: _Snapshot

    def __init__(self, root: Path) -> None:
        """Create the repository the sequence runs in.

        Parameters
        ----------
        root : Path
            Directory to create the repository in.

        """
        super().__init__()
        # Every example needs a repository of its own: the machine is built
        # once per example, and ``Repo.init`` over an existing repository
        # would hand the next one the branches the last one left behind.
        self.repo = git_repo_helpers.seed_repo(
            Path(tempfile.mkdtemp(dir=root, prefix="repo-")), branch=_TRUNK
        )
        self.store = stack_writes.GitStackRecordWriter(self.repo)
        self.live: dict[str, _Branch] = {}
        self._observed = _Snapshot.read(self.repo)

    @initialize()
    def start(self) -> None:
        """Reach a tombstone, a refresh, and an orphan, then generate freely.

        The classes the run requires are reached here rather than left to the
        generator, because the generator does not reach them reliably. A step
        draws one of a subset of the enabled rules, and that subset varies from
        run to run: over twenty runs of thirty examples and fifteen steps a
        refresh was reached in fifteen, and the first twelve steps of one run
        were twelve draws of the same no-argument rule. Narrowing the enabled
        rules to force a class fares worse — Hypothesis reports a flaky
        strategy, because a precondition that changes which rules are drawable
        makes a replayed example draw differently, and then a health check for
        filtering too much. So the sequence starts from a fixed state instead,
        reached through the same rules a generated step calls, each of which
        checks the invariants after it exactly as a generated step does.

        The steps, in order: a branch is created, recorded, refreshed, and
        entombed; the tombstoned name is taken by the next branch created,
        which retires the tombstone; that branch is recorded and then deleted
        through plain Git, which orphans the anchor it cannot carry away; the
        sweep clears the orphan, and the tombstones are pruned. What the
        generated steps do after that is unconstrained.
        """
        recorded = self.add_branch()
        self.create_record(recorded)
        self.refresh_record(recorded)
        self.entomb_recorded(recorded)
        successor = self.add_branch()
        self.create_record(successor)
        self.delete_through_git(successor)
        self.sweep()
        self.prune()

    @rule(target=_unrecorded)
    @precondition(lambda self: bool(self._reusable_names()))
    def add_branch(self) -> _Branch:
        """Create a branch stacked on the trunk, before ``git donkey`` records it."""
        boundary = self.repo.head.commit.hexsha
        branch = _Branch(
            name=self._reusable_names()[0],
            base=boundary,
            tip=git_repo_helpers.advance(self.repo),
        )
        self.live[branch.name] = branch
        self.repo.git.branch(branch.name, branch.tip)
        self.reached.add("add_branch")
        self._settle()
        return branch

    @rule(branch=consumes(_unrecorded), target=_recorded)
    def create_record(self, branch: _Branch) -> _Branch:
        """Record the branch, as ``git donkey`` does at its birth."""
        self.store.create(_record(branch))
        self.reached.add("create")
        self._settle()
        return branch

    @rule(branch=_recorded)
    def refresh_record(self, branch: _Branch) -> None:
        """Re-observe the branch's tip, as ``git wheresat --record`` does."""
        branch.tip = git_repo_helpers.commit_on(self.repo, branch.name)
        observed = self.store.read(branch.name)
        assert isinstance(observed, stack_records.StackRecord), (
            "the live branch must have a record"
        )
        self.store.refresh(
            _record(branch, evidence=_REFRESH_EVIDENCE),
            expected_old=self._observed_anchor(branch),
            expected_record=observed,
            completion_clock=fixed_refresh_clock,
        )
        self.reached.add("refresh")
        self._settle()

    @rule(branch=_recorded)
    def stale_refresh(self, branch: _Branch) -> None:
        """Refuse to overwrite a generation the second writer did not observe."""
        observed = self.store.read(branch.name)
        assert isinstance(observed, stack_records.StackRecord), "a record must exist"
        branch.tip = git_repo_helpers.commit_on(self.repo, branch.name)
        winner = _record(branch, evidence=_REFRESH_EVIDENCE)
        self.store.refresh(
            winner,
            expected_old=self._observed_anchor(branch),
            expected_record=observed,
            completion_clock=fixed_refresh_clock,
        )
        with pytest.raises(stack_record_ports.StackRecordConflictError):
            self.store.refresh(
                observed,
                expected_old=self._observed_anchor(branch),
                expected_record=observed,
                completion_clock=fixed_refresh_clock,
            )
        assert self.store.read(branch.name) == winner, "the winning record survives"
        self._settle()

    @rule(branch=_recorded)
    @precondition(lambda self: bool(self._unused_names()))
    def rename_branch(self, branch: _Branch) -> None:
        """Rename the branch, which carries its record and leaves its anchor."""
        previous = branch.name
        branch.name = self._unused_names()[0]
        del self.live[previous]
        self.live[branch.name] = branch
        self.repo.git.branch("-m", previous, branch.name)
        self.reached.add("rename")
        self._settle()

    @rule(branch=consumes(_recorded))
    def entomb_recorded(self, branch: _Branch) -> None:
        """Preserve the tip as a tombstone, then delete, as ``git plonk`` does."""
        self.reached.add("entomb_recorded")
        self._entomb(branch)

    @rule(branch=consumes(_unrecorded))
    def entomb_unrecorded(self, branch: _Branch) -> None:
        """Entomb a branch that has no record of its own, which is the norm."""
        self.reached.add("entomb_unrecorded")
        self._entomb(branch)

    @rule(branch=consumes(_recorded))
    def delete_through_git(self, branch: _Branch) -> None:
        """Delete the branch as a plain Git user would, record and all.

        ``git branch -D`` destroys the whole ``branch.<name>`` section along
        with the ref, so what survives is the anchor alone: the boundary
        commit, not the tip. The orphan this leaves is real — the sweep has to
        clear it — but there is no recorded tip left for the sweep to convert,
        which is exactly why ``git plonk`` writes its tombstone before it
        deletes rather than after.
        """
        self.repo.git.branch("-D", branch.name)
        del self.live[branch.name]
        self.reached.add("delete")
        self._settle()

    @rule(branch=consumes(_recorded))
    def delete_by_ref_surgery(self, branch: _Branch) -> None:
        """Delete the branch ref alone, leaving the record's values behind.

        This is the deletion that lets the sweep do its salvage: the record is
        still parseable, so the tip it recorded can be preserved as a
        tombstone. Nothing in this package deletes a branch this way, but other
        tools and scripts do, and it is the only route by which a foreign
        deletion leaves anything worth preserving.
        """
        self.repo.git.update_ref("-d", f"refs/heads/{branch.name}")
        del self.live[branch.name]
        self.reached.add("ref-surgery")
        self._settle()

    @rule()
    def sweep(self) -> None:
        """Clear the records whose branch has gone, as ``git plonk`` does.

        Two outcomes are distinguishable and both are checked: an orphan whose
        record still parses has its tip preserved as a tombstone, and one whose
        record was destroyed with the branch — the plain ``git branch -D``
        case — is cleared without a tombstone being invented for it. That the
        tombstone names the *recorded* tip, rather than merely existing, is
        pinned by the deterministic case below: reading the tip here would make
        the number of Git calls a step makes depend on the state it inherited,
        which Hypothesis reports as a flaky strategy.
        """
        if self.store.sweep(self.store.orphans()):
            self.reached.add("swept-tip")
        assert not self.store.orphans(), "the sweep leaves no orphan behind"
        self.reached.add("sweep")
        self._settle()

    @rule()
    def prune(self) -> None:
        """Prune within the retention window, which must delete nothing."""
        assert not self.store.prune(_EXPIRE), (
            "no tombstone written during this run is past the retention window"
        )
        self.reached.add("prune")
        self._settle()

    def _entomb(self, branch: _Branch) -> None:
        """Preserve ``branch``'s tip, delete the branch, then clear its record."""
        self.store.preserve_tip(branch.name, branch.tip)
        self.repo.git.branch("-D", branch.name)
        self.store.clear_record(branch.name)
        del self.live[branch.name]
        self.reached.add("tombstone")
        self._settle()

    def _reusable_names(self) -> list[str]:
        """Return names a new branch may take: no live branch, no record.

        A name carrying a record is not reusable, because ``create`` refuses to
        overwrite one: what birth should do with the record of a predecessor
        that happened to share the name is not yet decided, so the generated
        sequences never ask. A name carrying only a tombstone is reusable,
        because creating the branch retires that tombstone, and that is part of
        the lifecycle rather than an accident of it.

        The names with a record are those the last snapshot identified — the
        configuration section, the anchor, or both — which is exactly the set
        for which the reader reports anything other than ``RecordAbsent``.

        Returns
        -------
        list[str]
            The free names, in a fixed order so a sequence is reproducible.

        """
        identified = _identified_names(self._observed)
        return [
            name for name in _NAMES if name not in self.live and name not in identified
        ]

    def _unused_names(self) -> list[str]:
        """Return names a rename may take: reusable, and not tombstoned either.

        A rename carries a live record to a new name. Landing it beside a
        tombstone would put one name in two of INV-10's states at once, and a
        test that generated it would be asking the design to answer a question
        it has not answered: nothing in the lifecycle retires a tombstone when
        a *record* arrives at a name, because only ``create`` retires one and a
        rename does not reach ``create``. A branch created from the trunk is
        unrecorded and takes a tombstoned name legitimately, so this restriction
        applies to the rename target alone.

        Returns
        -------
        list[str]
            The free names a rename may land on.

        """
        tombstones = set(self._observed.tombstones)
        return [name for name in self._reusable_names() if name not in tombstones]

    def _observed_anchor(self, branch: _Branch) -> str:
        """Return the anchor value observed for ``branch``, or ``""`` if none.

        A caller has to state what it observed, and after a rename what it
        observes is an absent anchor under the new name even though the record
        is present. An absent anchor is reported as the empty value, which is
        how a caller states that it observed no anchor at all.

        Returns
        -------
        str
            The anchor's value, or the empty value when there is none.

        """
        try:
            observed = self.repo.git.rev_parse(
                "--verify", "--quiet", stack_record_git.base_ref_path(branch.name)
            )
        except GitCommandError:
            return ""
        return str(observed).strip()

    def _settle(self) -> None:
        """Check INV-10 and INV-9 after one step of the sequence."""
        self._observed = _Snapshot.read(self.repo)
        for name in _NAMES:
            _assert_exclusive(self._observed, name)
        orphans = set(self.store.orphans())
        if orphans:
            self.reached.add("orphan")
        assert orphans == (
            _identified_names(self._observed) - self._observed.branches
        ), "the records whose branch has gone are exactly the orphans reported"


def _record(
    branch: _Branch, *, evidence: str = stack_records.EVIDENCE_BIRTH
) -> stack_records.StackRecord:
    """Return the record for ``branch`` as the machine last observed it."""
    return stack_records.StackRecord(
        branch=branch.name,
        parent=_PARENT,
        base=branch.base,
        recorded_from=branch.tip,
        evidence=evidence,
    )


def test_the_lifecycle_never_leaves_a_branch_in_two_states(tmp_path: Path) -> None:
    """INV-10 over generated operation sequences, checked after every step."""

    class _RootedLifecycle(_Lifecycle):
        """The lifecycle machine, creating its repositories in ``tmp_path``."""

        def __init__(self) -> None:
            """Bind the root, because Hypothesis constructs without arguments."""
            super().__init__(tmp_path)

    _Lifecycle.reached.clear()
    run_state_machine_as_test(
        _RootedLifecycle,
        settings=settings(max_examples=20, stateful_step_count=12),
    )

    assert _Lifecycle.reached >= _REQUIRED, (
        "the run must reach a tombstone, a refresh, and an orphan, or the "
        "checks above would pass vacuously: reached "
        f"{sorted(_Lifecycle.reached)}"
    )


def test_the_sweep_preserves_the_tip_a_ref_only_deletion_left(
    tmp_path: Path,
) -> None:
    """A salvageable orphan's recorded tip becomes the tombstone, exactly.

    The state machine above checks that the sweep leaves no orphan, which a
    sweep that cleared without preserving would also satisfy. This drives the
    one sequence that makes the tip recoverable -- record the branch, delete
    only its ref -- and asserts the tombstone names the tip the record carried,
    so a sweep that dropped the salvage is red.
    """
    repo = git_repo_helpers.seed_repo(tmp_path / "repo", branch=_TRUNK)
    base = repo.head.commit.hexsha
    repo.git.branch("child", base)
    tip = git_repo_helpers.commit_on(repo, "child")
    store = stack_writes.GitStackRecordWriter(repo)
    store.create(
        stack_records.StackRecord(
            branch="child",
            parent=_PARENT,
            base=base,
            recorded_from=tip,
            evidence=stack_records.EVIDENCE_BIRTH,
        )
    )
    repo.git.update_ref("-d", "refs/heads/child")
    orphans = store.orphans()
    assert orphans == ("child",), "the record outlived its branch"

    swept = store.sweep(orphans)

    assert swept == ("child",), "the record's parseable tip is salvageable"
    assert store.tombstone("child") == tip, (
        "the tombstone names the tip the record carried, not another commit"
    )
    assert store.read("child") == stack_records.RecordAbsent(), (
        "and the live record is cleared once the tip is preserved"
    )


def test_the_exclusivity_check_rejects_a_record_beside_a_tombstone(
    tmp_path: Path,
) -> None:
    """The negative control: a leaky create must be rejected, not tolerated."""
    repo = git_repo_helpers.seed_repo(tmp_path / "repo", branch=_TRUNK)
    tip = repo.head.commit.hexsha
    repo.git.branch("child", tip)
    store = stack_writes.GitStackRecordWriter(repo)
    store.create(
        stack_records.StackRecord(
            branch="child",
            parent=_PARENT,
            base=tip,
            recorded_from=tip,
            evidence=stack_records.EVIDENCE_BIRTH,
        )
    )
    # The state a create that forgot to retire the tombstone would leave: the
    # name is live again, and still described by its previous incarnation.
    repo.git.update_ref(
        "--create-reflog", stack_record_git.tombstone_ref_path("child"), tip
    )

    with pytest.raises(AssertionError, match="live record and a tombstone"):
        _assert_exclusive(_Snapshot.read(repo), "child")
