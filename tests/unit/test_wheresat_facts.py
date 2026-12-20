"""What the content question makes of the commits above a candidate boundary.

Gate 7 asks whether a replay range holds work the target has already taken, and
two of its four clauses read history: the suffix clause asks what the parent
head reaches, and the patch clause compares the range's cumulative patch with
the one the landing applied. A third compares trees, and the fourth compares
every prefix of the range with the landing, both by patch identifier and by
the per-path state change. The content and prefix clauses are the ones that
survive a parent that was rewritten before it merged, because a rewrite moves a
commit and keeps its content.

The tree clause compares trees, and sitting at a tree is not the same as
applying it. The shape ``git wheresat`` exists for is exactly where the two come
apart: a squash merge leaves the parent head's content on the trunk, so any
commit above the boundary that carries nothing of its own sits at the landed
content without applying any of it. A comparison that named such a commit would
refuse the boundary it was asked about — and the run would print a rebase it had
just told the reader not to run — so the commits that apply nothing are left out
of what the tree clause sees. The prefix clause's path comparison is what
catches a single commit that combines landed work with child work, whose patch
identifier differs from the landing's.

The repository each test builds is real, because the question is Git's own: a
commit applies the difference between its tree and its first parent's, and a
double would assert this module's belief about that rather than Git's answer.

Usage
-----
Run this module directly with pytest::

    python -m pytest -k test_wheresat_facts -q
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git_donkey import (
    stack_store,
    wheresat_collect,
    wheresat_facts,
    wheresat_gates,
    wheresat_graph,
    wheresat_records,
)
from git_donkey.wheresat_errors import WheresatGraphError
from git_donkey.wheresat_faults import Fault
from git_donkey.wheresat_heads import ParentHead
from git_donkey.wheresat_records import (
    Ancestry,
    AttestedCandidate,
    BoundaryRequest,
    EvidenceKind,
    GateOutcome,
    GraphFacts,
    range_key,
)
from tests import git_repo_helpers
from tests.unit.wheresat_helpers import (
    DEFAULT_WINDOW,
    parent_pull_request,
)

if typ.TYPE_CHECKING:
    from pathlib import Path

    from git import Repo

    from git_donkey import wheresat_ports

_CHILD: typ.Final = "child"
"""Branch the run is asked about, which is where the test's commits are made."""

_TRUNK: typ.Final = "main"
"""Branch the squash merge lands on, and the child's default target."""

_PARENT: typ.Final = "parent"
"""Branch the child was cut from, which is the boundary's own branch."""

_TWO_COMMITS: typ.Final = 2
"""Prefix count of a two-commit replay range, the shortest that has a prefix."""

_THREE_COMMITS: typ.Final = 3
"""Prefix count of a three-commit replay range."""

_PREFIX_LISTING_CALL: typ.Final = 2
"""Call number of the prefix scan's unfiltered range listing."""


def _fault_text(fault: Fault | str) -> str:
    """Return the reason a facts fault reports."""
    return fault.reason if isinstance(fault, Fault) else fault


_PARENT_FILE: typ.Final = "parent.txt"
"""File the parent commits and the squash merge lands."""

_PARENT_WORK: typ.Final = "parent work"
"""Contents the parent commits, which is the content the landing carries."""

_CHILD_EDIT: typ.Final = "changed by the child"
"""Contents the child writes over the parent's, which applies a change."""

_CHILD_WORK: typ.Final = "child work"
"""Contents the child commits to its own file, which is independent of the parent."""

_TRUNK_FILE: typ.Final = "trunk.txt"
"""File the trunk commits independently of the parent."""

_TRUNK_WORK: typ.Final = "trunk work"
"""Contents the trunk commits, which the landing's tree carries beside the parent's."""


@dataclasses.dataclass(frozen=True, slots=True)
class _SquashedParent:
    """A child cut from a parent that was squash-merged into the trunk.

    Attributes
    ----------
    repo : Repo
        Repository every commit of the shape lives in, with ``child`` checked
        out so a test's own commits land on the right branch.
    root : Path
        Directory that repository lives in, which its files are written under.
    boundary : str
        Commit the child was cut from: the parent's own head, whose tree the
        landing carries.
    parent_head : str
        Commit the parent's branch names now. It is the boundary unless the
        parent was rewritten, in which case it is the rebuilt commit.
    landed : str
        Commit the squash merge left on the trunk.
    target : str
        Commit the run replays onto, which is where the landing is.
    graph : object, optional
        A graph double to use instead of the repository's own graph port.

    """

    repo: Repo
    root: Path
    boundary: str
    parent_head: str
    landed: str
    target: str
    graph: object = None
    recorded_target: str | None = None


def _squashed_parent(root: Path) -> _SquashedParent:
    """Build the squash-merge shape and leave the child checked out at its head.

    The parent commits a file the child's own history then reaches, and the
    trunk takes the same content as one squash commit, so the landed commit's
    tree is the boundary's. That equality is what the tests below turn on: it
    is what puts a commit that applies nothing at the landed content whenever
    the child commits one.

    Parameters
    ----------
    root : Path
        Directory the repository is created in.

    Returns
    -------
    _SquashedParent
        The repository and the three commits that describe the shape.

    """
    repo_path = root / "repo"
    repo = git_repo_helpers.seed_repo(repo_path)
    repo.git.checkout("-b", _PARENT)
    boundary = git_repo_helpers.commit_file(
        repo, repo_path / _PARENT_FILE, _PARENT_WORK, "Parent work"
    )
    repo.git.checkout(_TRUNK)
    repo.git.merge("--squash", _PARENT)
    repo.git.commit("-m", "Squash-merge the parent")
    landed = repo.head.commit.hexsha
    repo.git.checkout("-b", _CHILD, boundary)
    return _SquashedParent(
        repo=repo,
        root=repo_path,
        boundary=boundary,
        parent_head=boundary,
        landed=landed,
        target=landed,
    )


def _rewritten_parent_beside_trunk(root: Path) -> _SquashedParent:
    """Build a rewritten parent whose landing sits beside an unrelated trunk commit.

    The trunk commits a file of its own before the parent is rebuilt and
    squash-merged, so the landed tree carries both the parent's work and the
    trunk's. The child is cut from the trunk's seed commit — a boundary below
    the parent's old commit — so a replay range above it can hold the parent's
    work without any whole-range comparison naming the landing.

    Returns
    -------
    _SquashedParent
        The repository and the commits that describe the rewritten shape.
    """
    repo_path = root / "repo"
    repo = git_repo_helpers.seed_repo(repo_path)
    boundary = repo.head.commit.hexsha
    repo.git.checkout("-b", _PARENT)
    git_repo_helpers.commit_file(
        repo, repo_path / _PARENT_FILE, _PARENT_WORK, "Parent work"
    )
    repo.git.checkout(_TRUNK)
    git_repo_helpers.commit_file(
        repo, repo_path / _TRUNK_FILE, _TRUNK_WORK, "Trunk work"
    )
    repo.git.checkout("-B", _PARENT, _TRUNK)
    parent_head = git_repo_helpers.commit_file(
        repo, repo_path / _PARENT_FILE, _PARENT_WORK, "Rewritten parent work"
    )
    repo.git.checkout(_TRUNK)
    repo.git.merge("--squash", _PARENT)
    repo.git.commit("--no-gpg-sign", "--no-verify", "-m", "Squash-merge the parent")
    landed = repo.head.commit.hexsha
    repo.git.checkout("-b", _CHILD, boundary)
    return _SquashedParent(
        repo=repo,
        root=repo_path,
        boundary=boundary,
        parent_head=parent_head,
        landed=landed,
        target=landed,
    )


def _commit_together(
    shape: _SquashedParent, files: dict[str, str], message: str
) -> str:
    """Write several files, commit them as one commit, and return its ID."""
    for name, text in files.items():
        (shape.root / name).write_text(text, encoding="utf-8")
    shape.repo.git.add(*files)
    shape.repo.git.commit("--no-gpg-sign", "--no-verify", "-m", message)
    return shape.repo.head.commit.hexsha


def _gate_seven(
    shape: _SquashedParent, child_tip: str, facts: GraphFacts
) -> wheresat_gates.GateResult:
    """Return gate 7's result for the boundary of ``shape`` at ``child_tip``."""
    parent = parent_pull_request(head_sha=shape.parent_head, landed=shape.landed)
    request = wheresat_records.BoundaryRequest(
        branch=_CHILD,
        child_tip=child_tip,
        target=shape.target,
        parent=parent.identity,
        deep=False,
        heuristic_window=DEFAULT_WINDOW,
        offline=False,
    )
    candidate = AttestedCandidate(
        commit=shape.boundary,
        kind=EvidenceKind.STACK_RECORD_BIRTH,
        source="stack record",
    )
    results = wheresat_gates.gate_results(request, candidate, facts, parent)
    return next(
        one
        for one in results
        if one.name is wheresat_gates.GateName.REPLAY_RANGE_EXCLUDES_LANDED_WORK
    )


def _collected(
    shape: _SquashedParent,
    *,
    candidate: str,
    child_tip: str,
    window: int = DEFAULT_WINDOW,
) -> wheresat_facts.CollectedFacts:
    """Return the facts and faults a run about ``candidate`` would assemble.

    The run is given a parent pull request whose head is the boundary and whose
    integration is the landing, because that is the pair gate 7 needs before it
    asks the content question at all: the question is asked from the landed
    commit's side, and it is asked about nothing when there is no landing.

    Parameters
    ----------
    shape : _SquashedParent
        The repository and the commits the run reasons about.
    candidate : str
        Commit the run proposes as the boundary.
    child_tip : str
        Commit the child branch is at, which the range is listed up to.
    window : int, optional
        The heuristic window the request carries.

    Returns
    -------
    wheresat_facts.CollectedFacts
        The graph answers the gates read, the twins of every listed range, and
        the reasons for every question that could not be put.

    """
    parent = parent_pull_request(head_sha=shape.parent_head, landed=shape.landed)
    head = ParentHead(shape.parent_head, ref=None)
    port = (
        shape.graph
        if shape.graph is not None
        else wheresat_graph.GitWheresatGraph(shape.repo)
    )
    return wheresat_facts.assemble_facts(
        wheresat_collect.CollectionContext(
            request=BoundaryRequest(
                branch=_CHILD,
                child_tip=child_tip,
                target=shape.target,
                parent=parent.identity,
                deep=False,
                heuristic_window=window,
                offline=False,
            ),
            target_ref=None,
            parent=parent,
            graph=typ.cast("wheresat_ports.WheresatGraph", port),
            records=stack_store.GitStackRecordReader(shape.repo),
            parent_head=head,
        ),
        wheresat_collect.CollectedEvidence(
            candidates=(
                AttestedCandidate(
                    commit=candidate,
                    kind=EvidenceKind.STACK_RECORD_BIRTH,
                    source="stack record",
                ),
            ),
            parent_head=head,
            recorded_from=None,
            recorded_target=shape.recorded_target,
        ),
    )


def _facts(
    shape: _SquashedParent,
    *,
    candidate: str,
    child_tip: str,
    window: int = DEFAULT_WINDOW,
) -> GraphFacts:
    """Return the facts a run about ``candidate`` would assemble."""
    return _collected(
        shape, candidate=candidate, child_tip=child_tip, window=window
    ).facts


class _FailingPrefixListing:
    """Graph double whose second unfiltered range listing fails."""

    def __init__(self, inner: wheresat_ports.WheresatGraph) -> None:
        """Wrap ``inner`` and count its unfiltered range listings."""
        self._inner = inner
        self._unfiltered = 0

    def __getattr__(self, name: str) -> object:
        """Return an attribute the wrapped graph answers."""
        return getattr(self._inner, name)

    def commits_in_range(
        self,
        exclude: str,
        include: str,
        *,
        not_reachable_from: str | None = None,
    ) -> tuple[str, ...]:
        """Fail the prefix listing while leaving the range listing intact."""
        if not_reachable_from is None:
            self._unfiltered += 1
            if self._unfiltered == _PREFIX_LISTING_CALL:
                msg = "prefix listing failed"
                raise WheresatGraphError(msg)
        return self._inner.commits_in_range(
            exclude, include, not_reachable_from=not_reachable_from
        )


def test_ordering_a_squash_against_an_earlier_refresh_target(tmp_path: Path) -> None:
    """The actual graph distinguishes a later landing from divergent histories."""
    shape = _squashed_parent(tmp_path)
    tip = git_repo_helpers.advance(shape.repo, message="Child work")
    before = shape.repo.commit(shape.landed).parents[0].hexsha
    earlier = dataclasses.replace(shape, recorded_target=before)
    facts = _facts(earlier, candidate=shape.boundary, child_tip=tip)
    assert facts.ancestry[shape.landed, before] is Ancestry.NOT_ANCESTOR, facts
    assert facts.ancestry[before, shape.landed] is Ancestry.ANCESTOR, facts


def test_a_commit_that_applies_nothing_is_not_a_twin(tmp_path: Path) -> None:
    """A commit at the landed content that changes nothing carries no work.

    This is the boundary the squash shape produces: the child is cut from the
    parent's head, commits nothing above it, and its tree is therefore the
    landing's tree. Naming it would refuse the boundary on a comparison that
    says only that the two hold the same content, which a replay of the commit
    would not apply a second time — it would drop it.
    """
    shape = _squashed_parent(tmp_path)
    nothing = git_repo_helpers.advance(shape.repo, message="Nothing at all")

    facts = _facts(shape, candidate=shape.boundary, child_tip=nothing)

    assert facts.landed_twins[range_key(shape.boundary, nothing)] == (), (
        "a commit that applies nothing is not work the target has already taken"
    )


def test_the_prefix_scan_records_one_identifier_per_length(tmp_path: Path) -> None:
    """The scan answers a real repository, one identifier per prefix length.

    Gate 7 asks the per-prefix question of a live graph, so the wiring has to
    be exercised against Git rather than only against synthetic facts: two
    commits above the boundary must yield two identifiers, with the shorter
    prefix's identifier distinct from the whole range's cumulative one and the
    longest prefix matching it. A producer that asked about the tip for every
    position would record the whole range's identifier twice and fail the
    difference assertion.
    """
    shape = _squashed_parent(tmp_path)
    git_repo_helpers.commit_file(
        shape.repo, shape.root / "first.txt", "first", "First child commit"
    )
    tip = git_repo_helpers.commit_file(
        shape.repo, shape.root / "second.txt", "second", "Second child commit"
    )

    facts = _facts(shape, candidate=shape.boundary, child_tip=tip)

    key = range_key(shape.boundary, tip)
    prefixes = facts.prefix_patches[key]

    assert len(prefixes) == len(facts.range_contents[key].commits), (
        "one identifier is recorded per prefix length"
    )
    assert all(prefixes), "every prefix of a two-commit range was identified"
    assert prefixes[0] != facts.cumulative_patch[shape.boundary], (
        "the shorter prefix differs from the whole range's cumulative identifier"
    )
    assert prefixes[-1] == facts.cumulative_patch[shape.boundary], (
        "the longest prefix is the whole range, so the two agree"
    )


def test_a_range_longer_than_the_window_is_not_scanned(tmp_path: Path) -> None:
    """A range past the window records no prefixes, so gate 7 cannot pass it.

    The scan costs a diff and a patch identifier per position, so it stops at
    the run's own window. A range past that bound is left out of the mapping
    rather than half-scanned: an absent key is what the gate reads as
    indeterminate, so the bound cannot silently become a clean answer.
    """
    shape = _squashed_parent(tmp_path)
    first = git_repo_helpers.commit_file(
        shape.repo, shape.root / "one.txt", "one", "First"
    )
    tip = git_repo_helpers.commit_file(
        shape.repo, shape.root / "two.txt", "two", "Second"
    )

    facts = _facts(shape, candidate=shape.boundary, child_tip=tip, window=1)

    assert range_key(shape.boundary, tip) not in facts.prefix_patches, (
        "a two-commit range against a one-commit window is not scanned"
    )
    assert first != tip, "the range really holds two commits"


def test_a_range_equal_to_the_window_is_scanned(tmp_path: Path) -> None:
    """The bound is inclusive: a range exactly as long as the window is read.

    Without this the previous case could pass by never scanning at all.
    """
    shape = _squashed_parent(tmp_path)
    git_repo_helpers.commit_file(shape.repo, shape.root / "one.txt", "one", "First")
    tip = git_repo_helpers.commit_file(
        shape.repo, shape.root / "two.txt", "two", "Second"
    )

    facts = _facts(shape, candidate=shape.boundary, child_tip=tip, window=2)

    assert len(facts.prefix_patches[range_key(shape.boundary, tip)]) == _TWO_COMMITS, (
        "a range exactly as long as the window is scanned in full"
    )


def test_a_prefix_listing_fault_is_reported_while_the_range_stays_unscanned(
    tmp_path: Path,
) -> None:
    """A listing that fails is a fault, not a range quietly past the window.

    The range listing and the prefix listing ask Git the same unfiltered
    question. When the prefix listing fails, the fault is reported so the run
    says what could not be read, while the range is left unscanned so gate 7
    reads it as indeterminate rather than clear.
    """
    shape = _squashed_parent(tmp_path)
    git_repo_helpers.commit_file(shape.repo, shape.root / "one.txt", "one", "First")
    tip = git_repo_helpers.commit_file(
        shape.repo, shape.root / "two.txt", "two", "Second"
    )
    failing = dataclasses.replace(
        shape,
        graph=_FailingPrefixListing(wheresat_graph.GitWheresatGraph(shape.repo)),
    )

    collected = _collected(failing, candidate=shape.boundary, child_tip=tip)

    assert any(
        "prefix listing failed" in _fault_text(fault) for fault in collected.faults
    ), f"the failed prefix listing must be reported, got: {collected.faults}"
    assert range_key(shape.boundary, tip) not in collected.facts.prefix_patches, (
        "a range whose prefix listing failed is not recorded as scanned"
    )


def _clauses(
    shape: _SquashedParent, tip: str, facts: GraphFacts
) -> tuple[
    wheresat_gates._Clause,
    wheresat_gates._Clause,
    wheresat_gates._Clause,
    wheresat_gates._Clause,
]:
    """Return gate 7's four clauses for the shape's boundary at ``tip``."""
    key = range_key(shape.boundary, tip)
    contents = facts.range_contents[key]
    without_parent = facts.range_minus_parent[key]
    return (
        wheresat_gates._suffix_clause(shape.boundary, tip, contents, without_parent),
        wheresat_gates._patch_clause(shape.boundary, facts),
        wheresat_gates._tree_clause(shape.boundary, tip, facts),
        wheresat_gates._prefix_clause(shape.boundary, tip, facts),
    )


def test_a_prefix_reapplying_the_landed_patch_refuses_the_boundary(
    tmp_path: Path,
) -> None:
    """A rewritten parent's range whose first commit applies the landed patch fails.

    The parent was rebuilt and merged, so the rewritten head reaches none of
    the replay commits and the child's range starts with a commit that adds
    the landed file exactly as the landing added it. All three whole-range
    clauses pass; only the prefix clause sees the first commit's patch
    identifier matched the landing's. The assertion names that clause and
    would fail if it answered a constant ``PASSED``.
    """
    shape = _rewritten_parent_beside_trunk(tmp_path)
    reapplied = git_repo_helpers.commit_file(
        shape.repo, shape.root / _PARENT_FILE, _PARENT_WORK, "Apply the parent work"
    )
    tip = git_repo_helpers.commit_file(
        shape.repo,
        shape.root / git_repo_helpers.CHILD_FILE,
        _CHILD_WORK,
        "Child work",
    )

    facts = _facts(shape, candidate=shape.boundary, child_tip=tip)
    suffix, patch, tree, prefix = _clauses(shape, tip, facts)
    gate = _gate_seven(shape, tip, facts)

    assert reapplied != tip, "the re-applying commit is not the range's tip"
    assert suffix.outcome is GateOutcome.PASSED, suffix
    assert patch.outcome is GateOutcome.PASSED, patch
    assert tree.outcome is GateOutcome.PASSED, tree
    assert prefix.outcome is GateOutcome.FAILED, prefix
    assert "applies exactly the patch the parent landed" in prefix.detail, prefix.detail
    assert gate.outcome is GateOutcome.FAILED, gate
    assert gate.detail == prefix.detail, (
        "the prefix clause is the one that refuses the range"
    )


def test_a_mixed_commit_reapplying_landed_work_is_refused_by_the_prefix_clause(
    tmp_path: Path,
) -> None:
    """One replay commit combining landed and child work fails via prefix clause.

    The single commit adds the parent's landed file and the child's own file
    together. Its patch identifier differs from the landing's because of the
    child work, the landed tree differs because the trunk carries its own file,
    and the rewritten parent head reaches none of the range — so all three
    whole-range clauses pass. The prefix clause compares paths and sees the
    landing's exact change to ``parent.txt`` re-applied in the first prefix.
    """
    shape = _rewritten_parent_beside_trunk(tmp_path)
    tip = _commit_together(
        shape,
        {_PARENT_FILE: _PARENT_WORK, git_repo_helpers.CHILD_FILE: _CHILD_WORK},
        "Re-apply the parent work beside child work",
    )

    facts = _facts(shape, candidate=shape.boundary, child_tip=tip)
    suffix, patch, tree, prefix = _clauses(shape, tip, facts)
    gate = _gate_seven(shape, tip, facts)

    assert suffix.outcome is GateOutcome.PASSED, suffix
    assert patch.outcome is GateOutcome.PASSED, patch
    assert tree.outcome is GateOutcome.PASSED, tree
    assert prefix.outcome is GateOutcome.FAILED, prefix
    assert "prefix of 1 commit(s)" in prefix.detail, prefix.detail
    assert _PARENT_FILE in prefix.detail, prefix.detail
    assert gate.outcome is GateOutcome.FAILED, gate
    assert gate.detail == prefix.detail, (
        "the prefix clause is the one that refuses the mixed range"
    )


def test_a_mixed_commit_with_a_different_change_to_a_landed_path_is_indeterminate(
    tmp_path: Path,
) -> None:
    """A replay prefix touching a landed path in another way cannot be cleared.

    The single commit writes different contents to the parent's landed file
    beside its own work. Its change is not the landing's and does not build on
    the landed content, so the evidence cannot establish that the range is
    safe; the prefix clause reports that rather than passing it.
    """
    shape = _rewritten_parent_beside_trunk(tmp_path)
    tip = _commit_together(
        shape,
        {
            _PARENT_FILE: f"{_PARENT_WORK} plus child",
            git_repo_helpers.CHILD_FILE: _CHILD_WORK,
        },
        "Change the parent's file beside child work",
    )

    facts = _facts(shape, candidate=shape.boundary, child_tip=tip)
    suffix, patch, tree, prefix = _clauses(shape, tip, facts)
    gate = _gate_seven(shape, tip, facts)

    assert suffix.outcome is GateOutcome.PASSED, suffix
    assert patch.outcome is GateOutcome.PASSED, patch
    assert tree.outcome is GateOutcome.PASSED, tree
    assert prefix.outcome is GateOutcome.INDETERMINATE, prefix
    assert "prefix of 1 commit(s)" in prefix.detail, prefix.detail
    assert gate.outcome is GateOutcome.INDETERMINATE, gate
    assert gate.detail == prefix.detail, (
        "the prefix clause is the one that leaves the mixed range open"
    )


def test_a_linear_child_range_is_cleared_by_the_prefix_clause(tmp_path: Path) -> None:
    """The control: a child range touching only its own paths passes.

    The child commits twice to its own file above the rewritten parent's
    boundary. Every prefix touches a path the landing did not, so the prefix
    clause reports the range clear with a detail naming how many prefixes it
    compared; replacing the clause with a constant ``PASSED`` loses that
    detail and fails this case.
    """
    shape = _rewritten_parent_beside_trunk(tmp_path)
    git_repo_helpers.commit_file(
        shape.repo, shape.root / git_repo_helpers.CHILD_FILE, "child", "Child work"
    )
    tip = git_repo_helpers.commit_file(
        shape.repo,
        shape.root / git_repo_helpers.CHILD_FILE,
        _CHILD_WORK,
        "More child work",
    )

    facts = _facts(shape, candidate=shape.boundary, child_tip=tip)
    suffix, patch, tree, prefix = _clauses(shape, tip, facts)
    gate = _gate_seven(shape, tip, facts)

    assert suffix.outcome is GateOutcome.PASSED, suffix
    assert patch.outcome is GateOutcome.PASSED, patch
    assert tree.outcome is GateOutcome.PASSED, tree
    assert prefix.outcome is GateOutcome.PASSED, prefix
    assert f"none of the {_TWO_COMMITS} prefix(es)" in prefix.detail, prefix.detail
    assert gate.outcome is GateOutcome.PASSED, gate


def test_restoring_inherited_content_does_not_repeat_the_landing(
    tmp_path: Path,
) -> None:
    """A temporary edit followed by restoration leaves only the child's work."""
    shape = _squashed_parent(tmp_path)
    git_repo_helpers.commit_file(
        shape.repo, shape.root / _PARENT_FILE, "changed", "Change the parent work"
    )
    git_repo_helpers.commit_file(
        shape.repo, shape.root / _PARENT_FILE, _PARENT_WORK, "Re-apply the parent work"
    )
    tip = git_repo_helpers.commit_file(
        shape.repo, shape.root / git_repo_helpers.CHILD_FILE, "child", "Child work"
    )

    facts = _facts(shape, candidate=shape.boundary, child_tip=tip)
    key = range_key(shape.boundary, tip)
    suffix, patch, tree, prefix = _clauses(shape, tip, facts)
    gate = _gate_seven(shape, tip, facts)

    assert len(facts.prefix_patches[key]) == _THREE_COMMITS, (
        "one prefix identifier is recorded per commit"
    )
    assert len(facts.prefix_changes[key]) == _THREE_COMMITS, (
        "one prefix change mapping is recorded per commit"
    )
    assert suffix.outcome is GateOutcome.PASSED, suffix
    assert patch.outcome is GateOutcome.PASSED, patch
    assert prefix.outcome is GateOutcome.PASSED, prefix
    assert tree.outcome is GateOutcome.PASSED, tree
    assert gate.outcome is GateOutcome.PASSED, gate


def test_reapplying_the_exact_landed_change_still_fails(tmp_path: Path) -> None:
    """Deleting the inherited file and repeating the original addition is unsafe."""
    shape = _squashed_parent(tmp_path)
    shape.repo.git.rm(_PARENT_FILE)
    shape.repo.git.commit("-m", "Remove the parent's file")
    restored = git_repo_helpers.commit_file(
        shape.repo,
        shape.root / _PARENT_FILE,
        _PARENT_WORK,
        "Put the parent's file back",
    )
    nothing = git_repo_helpers.advance(shape.repo, message="Nothing at all")

    facts = _facts(shape, candidate=shape.boundary, child_tip=nothing)

    assert facts.landed_twins[range_key(shape.boundary, nothing)] == (restored,), (
        "the commit applying the landed content is named, and the no-op is not"
    )
    assert _gate_seven(shape, nothing, facts).outcome is GateOutcome.FAILED, facts


def test_unknown_boundary_tree_cannot_clear_a_restoration(tmp_path: Path) -> None:
    """A failed comparison leaves the tree question unanswered."""
    shape = _squashed_parent(tmp_path)

    class MissingTree(wheresat_graph.GitWheresatGraph):
        """Refuse the candidate tree while answering the remaining questions."""

        def tree_of(self, rev: str) -> str:
            """Simulate a missing tree at the replay boundary."""
            if rev == shape.boundary:
                message = "boundary tree unavailable"
                raise WheresatGraphError(message)
            return super().tree_of(rev)

    git_repo_helpers.commit_file(
        shape.repo, shape.root / _PARENT_FILE, _CHILD_EDIT, "Temporary edit"
    )
    tip = git_repo_helpers.commit_file(
        shape.repo, shape.root / _PARENT_FILE, _PARENT_WORK, "Restore"
    )
    failing = dataclasses.replace(shape, graph=MissingTree(shape.repo))
    collected = _collected(failing, candidate=shape.boundary, child_tip=tip)
    facts = collected.facts
    assert range_key(shape.boundary, tip) not in facts.landed_twins, facts
    assert any(
        "boundary tree unavailable" in _fault_text(one) for one in collected.faults
    ), collected
    assert _gate_seven(shape, tip, facts).outcome is not GateOutcome.PASSED, facts
