"""What the content question makes of the commits above a candidate boundary.

Gate 7 asks whether a replay range holds work the target has already taken, and
two of its three clauses read history: the suffix clause asks what the parent
head reaches, and the patch clause compares the range's cumulative patch with
the one the landing applied. The third reads content, and it is the one that
survives a parent that was rewritten before it merged, because a rewrite moves
a commit and keeps its content.

That clause compares trees, and sitting at a tree is not the same as applying
it. The shape ``git wheresat`` exists for is exactly where the two come apart:
a squash merge leaves the parent head's content on the trunk, so any commit
above the boundary that carries nothing of its own sits at the landed content
without applying any of it. A comparison that named such a commit would refuse
the boundary it was asked about — and the run would print a rebase it had just
told the reader not to run — so the commits that apply nothing are left out of
what the clause sees.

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
from git_donkey.wheresat_heads import ParentHead
from git_donkey.wheresat_records import (
    AttestedCandidate,
    BoundaryRequest,
    EvidenceKind,
    GateOutcome,
    GraphFacts,
    range_key,
)
from tests import git_repo_helpers
from tests.unit.wheresat_helpers import DEFAULT_WINDOW, parent_pull_request

if typ.TYPE_CHECKING:
    from pathlib import Path

    from git import Repo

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

_PARENT_FILE: typ.Final = "parent.txt"
"""File the parent commits and the squash merge lands."""

_PARENT_WORK: typ.Final = "parent work"
"""Contents the parent commits, which is the content the landing carries."""

_CHILD_EDIT: typ.Final = "changed by the child"
"""Contents the child writes over the parent's, which applies a change."""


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
    landed : str
        Commit the squash merge left on the trunk, whose tree is the boundary's.
    target : str
        Commit the run replays onto, which is where the landing is.

    """

    repo: Repo
    root: Path
    boundary: str
    landed: str
    target: str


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
        repo=repo, root=repo_path, boundary=boundary, landed=landed, target=landed
    )


def _gate_seven(
    shape: _SquashedParent, child_tip: str, facts: GraphFacts
) -> wheresat_gates.GateResult:
    """Return gate 7's result for the boundary of ``shape`` at ``child_tip``."""
    parent = parent_pull_request(head_sha=shape.boundary, landed=shape.landed)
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


def _facts(
    shape: _SquashedParent,
    *,
    candidate: str,
    child_tip: str,
    window: int = DEFAULT_WINDOW,
) -> GraphFacts:
    """Return the facts a run about ``candidate`` would assemble.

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

    Returns
    -------
    GraphFacts
        The graph answers the gates read, with the twins of every listed range.

    """
    parent = parent_pull_request(head_sha=shape.boundary, landed=shape.landed)
    head = ParentHead(shape.boundary, ref=None)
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
            graph=wheresat_graph.GitWheresatGraph(shape.repo),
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
        ),
    ).facts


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
    commits above the boundary must yield two identifiers, each distinct from
    the whole range's cumulative one, because a prefix is genuinely a shorter
    diff and not the range's answer repeated.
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


def test_a_prefix_reapplying_the_landed_patch_refuses_the_boundary(
    tmp_path: Path,
) -> None:
    """A real mixed range does not establish the boundary.

    This is the shape the review reproduced, built from Git rather than from
    synthetic facts: a range whose prefixes include one that cannot be
    identified and one that re-applies the landing's content, beside the
    child's own work. Gate 7 must not pass it.

    What this case proves is the wiring — that the scan asks Git for the right
    bases and records what it gets — not that the prefix clause alone refuses.
    Isolating the clause needs a shape where all three whole-range checks pass
    while a prefix matches, which the synthetic case
    ``test_a_replay_prefix_that_applies_the_landed_patch_refuses`` supplies: it
    fails when the clause is removed, so the clause carries that assertion.
    """
    shape = _squashed_parent(tmp_path)
    # The boundary already holds the parent work, so a prefix that applies the
    # landing's patch is one that puts it back after removing it — the content
    # the squash carried, reached again by a change of the range's own.
    git_repo_helpers.commit_file(
        shape.repo, shape.root / _PARENT_FILE, "changed", "Change the parent work"
    )
    reapplied = git_repo_helpers.commit_file(
        shape.repo, shape.root / _PARENT_FILE, _PARENT_WORK, "Re-apply the parent work"
    )
    tip = git_repo_helpers.commit_file(
        shape.repo, shape.root / "child.txt", "child", "Child work"
    )

    facts = _facts(shape, candidate=shape.boundary, child_tip=tip)

    prefixes = facts.prefix_patches[range_key(shape.boundary, tip)]
    assert len(prefixes) == _THREE_COMMITS, (
        f"every prefix of the three-commit range was asked about: {prefixes!r}"
    )
    assert reapplied != tip, "the re-applying commit is not the range's tip"

    gate = _gate_seven(shape, tip, facts)
    assert gate.outcome is not GateOutcome.PASSED, (
        "gate 7 must not pass a range whose prefixes include one it could not "
        f"compare, and one that re-applies the landing: {gate!r} over {prefixes!r}"
    )


def test_a_range_names_the_commit_applying_the_landed_content(tmp_path: Path) -> None:
    """The range names the commit that applies it, and not the no-op above it.

    The child edits the file the landing carried and then puts it back, so the
    range holds one commit that reaches the landed content by applying a
    change, and one above it that applies nothing. Only the first is a second
    application of that content, so only the first is named.
    """
    shape = _squashed_parent(tmp_path)
    git_repo_helpers.commit_file(
        shape.repo, shape.root / _PARENT_FILE, _CHILD_EDIT, "Change the parent's file"
    )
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
