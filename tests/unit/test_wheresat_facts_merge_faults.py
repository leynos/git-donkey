"""The merge-listing fault tiers of ``git wheresat``'s graph facts.

A merge listing that Git cannot answer is a fault, and the tier it carries
decides whether it can overturn an established boundary. These cases build the
squash-merge shape and drive the assembled facts with graph doubles that fail a
merge listing for a chosen commit.
"""

from __future__ import annotations

import dataclasses
import typing as typ

import pytest

from git_donkey import (
    stack_store,
    wheresat_collect,
    wheresat_facts,
    wheresat_graph,
    wheresat_records,
)
from git_donkey.wheresat_errors import WheresatGraphError
from git_donkey.wheresat_faults import Fault, apply_collection_faults
from git_donkey.wheresat_heads import ParentHead
from git_donkey.wheresat_records import (
    AttestedCandidate,
    BoundaryRequest,
    EvidenceKind,
    EvidenceTier,
    InferredCandidate,
)
from tests import git_repo_helpers
from tests.unit.test_wheresat_facts import (
    _CHILD,
    _squashed_parent,
    _SquashedParent,
)
from tests.unit.wheresat_helpers import (
    DEFAULT_WINDOW,
    assessment_of,
    parent_pull_request,
    permissive,
)

_PREFIX_LISTING_CALL: typ.Final = 2
"""Call number of the prefix scan's unfiltered range listing."""

if typ.TYPE_CHECKING:
    from pathlib import Path

    from git_donkey import wheresat_ports


class _FailingMergeListing:
    """Graph double whose merge listing fails for chosen commits."""

    def __init__(
        self, inner: wheresat_ports.WheresatGraph, failing: tuple[str, ...]
    ) -> None:
        """Wrap ``inner`` and fail listing merges above ``failing``."""
        self._inner = inner
        self._failing = frozenset(failing)

    def __getattr__(self, name: str) -> object:
        """Return an attribute the wrapped graph answers."""
        return getattr(self._inner, name)

    def merge_commits_in_range(self, base: str, tip: str) -> tuple[str, ...]:
        """Fail the listing for a commit whose merges were made unreadable."""
        if base in self._failing:
            msg = "merge listing failed"
            raise WheresatGraphError(msg)
        return self._inner.merge_commits_in_range(base, tip)


class _FailingPatchIdentifier:
    """Graph double whose cumulative patch identifier fails for chosen bases."""

    def __init__(
        self, inner: wheresat_ports.WheresatGraph, failing: tuple[str, ...]
    ) -> None:
        """Wrap ``inner`` and fail patch identification for ``failing`` bases."""
        self._inner = inner
        self._failing = frozenset(failing)

    def __getattr__(self, name: str) -> object:
        """Return an attribute the wrapped graph answers."""
        return getattr(self._inner, name)

    def cumulative_patch_identifier(self, base: str, tip: str) -> str | None:
        """Fail the cumulative patch query for a chosen base."""
        if base in self._failing:
            msg = "cumulative patch identification failed"
            raise WheresatGraphError(msg)
        return self._inner.cumulative_patch_identifier(base, tip)


class _FailingAncestry:
    """Graph double whose ancestry query fails for chosen ordered pairs."""

    def __init__(
        self,
        inner: wheresat_ports.WheresatGraph,
        failing: set[tuple[str, str]],
    ) -> None:
        """Wrap ``inner`` and fail ancestry for ``failing`` ordered pairs."""
        self._inner = inner
        self._failing = frozenset(failing)

    def __getattr__(self, name: str) -> object:
        """Return an attribute the wrapped graph answers."""
        return getattr(self._inner, name)

    def is_ancestor(self, ancestor: str, descendant: str) -> wheresat_records.Ancestry:
        """Fail the ancestry question for a configured pair."""
        if (ancestor, descendant) in self._failing:
            msg = "ancestry query failed"
            raise WheresatGraphError(msg)
        return self._inner.is_ancestor(ancestor, descendant)


class _FailingRangeListing:
    """Graph double whose first unfiltered range listing fails per commit.

    The first unfiltered call for a commit is the replay range listing; the
    second is the prefix scan. Failing only the first leaves the prefix scan
    able to report its own fault without duplicating this one.
    """

    def __init__(
        self, inner: wheresat_ports.WheresatGraph, failing: tuple[str, ...]
    ) -> None:
        """Wrap ``inner`` and fail the first range listing for ``failing``."""
        self._inner = inner
        self._failing = frozenset(failing)
        self._unfiltered: dict[str, int] = {}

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
        """Fail the first unfiltered listing for a configured commit."""
        if not_reachable_from is None and exclude in self._failing:
            calls = self._unfiltered.get(exclude, 0) + 1
            self._unfiltered[exclude] = calls
            if calls == 1:
                msg = "range listing failed"
                raise WheresatGraphError(msg)
        return self._inner.commits_in_range(
            exclude, include, not_reachable_from=not_reachable_from
        )


class _FailingTree:
    """Graph double whose tree read fails for one revision."""

    def __init__(self, inner: wheresat_ports.WheresatGraph, failing: str) -> None:
        """Wrap ``inner`` and fail ``tree_of`` for ``failing``."""
        self._inner = inner
        self._failing = failing

    def __getattr__(self, name: str) -> object:
        """Return an attribute the wrapped graph answers."""
        return getattr(self._inner, name)

    def tree_of(self, rev: str) -> str:
        """Fail the tree read for the configured revision."""
        if rev == self._failing:
            msg = "tree read failed"
            raise WheresatGraphError(msg)
        return self._inner.tree_of(rev)


class _FailingPrefixListing:
    """Graph double whose second unfiltered range listing fails per commit.

    The replay-range listing is the first unfiltered call for a commit; the
    prefix scan's listing is the second. Failing only the second leaves the
    replay range intact and makes the prefix scan report its own fault.
    """

    def __init__(
        self, inner: wheresat_ports.WheresatGraph, failing: tuple[str, ...]
    ) -> None:
        """Wrap ``inner`` and fail the prefix listing for ``failing`` commits."""
        self._inner = inner
        self._failing = frozenset(failing)
        self._unfiltered: dict[str, int] = {}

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
        if not_reachable_from is None and exclude in self._failing:
            calls = self._unfiltered.get(exclude, 0) + 1
            self._unfiltered[exclude] = calls
            if calls == _PREFIX_LISTING_CALL:
                msg = "prefix listing failed"
                raise WheresatGraphError(msg)
        return self._inner.commits_in_range(
            exclude, include, not_reachable_from=not_reachable_from
        )


@dataclasses.dataclass(frozen=True, slots=True)
class _RequestOverrides:
    """Optional request fields a case overrides over the squash shape."""

    recorded_from: str | None = None
    target: str | None = None


def _collected_with(
    shape: _SquashedParent,
    candidates: tuple[
        wheresat_records.AttestedCandidate | wheresat_records.InferredCandidate, ...
    ],
    *,
    child_tip: str,
    overrides: _RequestOverrides | None = None,
) -> wheresat_facts.CollectedFacts:
    """Return facts assembled for an explicit candidate set."""
    fields = overrides if overrides is not None else _RequestOverrides()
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
                target=fields.target if fields.target is not None else shape.target,
                parent=parent.identity,
                deep=False,
                heuristic_window=DEFAULT_WINDOW,
                offline=False,
            ),
            target_ref=None,
            parent=parent,
            graph=typ.cast("wheresat_ports.WheresatGraph", port),
            records=stack_store.GitStackRecordReader(shape.repo),
            parent_head=head,
        ),
        wheresat_collect.CollectedEvidence(
            candidates=candidates,
            parent_head=head,
            recorded_from=fields.recorded_from,
        ),
    )


def _attested(commit: str) -> AttestedCandidate:
    """Return an attested candidate naming ``commit``."""
    return AttestedCandidate(
        commit=commit,
        kind=EvidenceKind.STACK_RECORD_BIRTH,
        source="stack record",
    )


def _inferred(commit: str) -> InferredCandidate:
    """Return an inferred candidate naming ``commit``."""
    return InferredCandidate(
        commit=commit,
        kind=EvidenceKind.TREE_IDENTITY,
        source="tree identity",
    )


def _commit_above(shape: _SquashedParent, name: str, text: str) -> str:
    """Commit a file above the boundary and return the new tip."""
    return git_repo_helpers.commit_file(shape.repo, shape.root / name, text, "Lead")


def _one_fault(
    collected: wheresat_facts.CollectedFacts, text: str, label: str
) -> Fault:
    """Return the single collected fault matching ``text``."""
    faults = [
        fault
        for fault in collected.faults
        if isinstance(fault, Fault) and text in fault.reason
    ]
    assert len(faults) == 1, f"one {label} fault expected, got {collected.faults}"
    return faults[0]


def _assert_preserved(
    collected: wheresat_facts.CollectedFacts, spec: _CaseSpec
) -> Fault:
    """Assert a fault leaves the permissive attested boundary established."""
    fault = _one_fault(collected, spec.text, spec.label)
    established = assessment_of(permissive())
    assert apply_collection_faults(established, collected.faults) is established, (
        f"an inferred-only {spec.label} fault leaves an attested boundary established"
    )
    return fault


def _assert_indeterminate(
    collected: wheresat_facts.CollectedFacts, spec: _CaseSpec
) -> Fault:
    """Assert a fault forces an indeterminate result retaining its reason."""
    fault = _one_fault(collected, spec.text, spec.label)
    established = assessment_of(permissive())
    forced = apply_collection_faults(established, collected.faults)
    assert isinstance(forced, wheresat_records.Indeterminate), (
        f"the {spec.label} fault must force an indeterminate answer"
    )
    assert any(spec.text in reason for reason in forced.reasons), (
        f"the indeterminate answer must retain the {spec.label} failure, got "
        f"{forced.reasons}"
    )
    return fault


@dataclasses.dataclass(frozen=True, slots=True)
class _CaseSpec:
    """One fault-tier case: how to build it, find its fault, and what tier it has."""

    label: str
    text: str
    kind: str
    inferred: bool
    expected_tier: EvidenceTier | None
    landing: bool = False


def _build_case(
    shape: _SquashedParent, spec: _CaseSpec
) -> wheresat_facts.CollectedFacts:
    """Build the fact set a case describes over the squash shape."""
    graph_type = {
        "merge": _FailingMergeListing,
        "patch": _FailingPatchIdentifier,
        "prefix": _FailingPrefixListing,
    }
    tip = shape.boundary
    inferred: str | None = None
    match (spec.inferred, spec.kind):
        case (True, "prefix"):
            inferred = _commit_above(shape, "lead.txt", "lead")
            tip = _commit_above(shape, "next.txt", "next")
        case (True, _):
            inferred = _commit_above(shape, "lead.txt", "lead")
            tip = inferred
        case (False, "prefix"):
            tip = _commit_above(shape, "lead.txt", "lead")
    failing_commit = inferred if inferred is not None else shape.boundary
    inner = wheresat_graph.GitWheresatGraph(shape.repo)
    match spec.kind:
        case "ancestry":
            graph = _FailingAncestry(inner, failing={(failing_commit, tip)})
        case "range":
            graph = _FailingRangeListing(inner, failing=(failing_commit,))
        case _:
            failing = (f"{shape.landed}^",) if spec.landing else (failing_commit,)
            graph = graph_type[spec.kind](inner, failing=failing)
    candidates: tuple[AttestedCandidate | InferredCandidate, ...] = (
        (_attested(shape.boundary), _inferred(inferred))
        if inferred is not None
        else (_attested(shape.boundary),)
    )
    return _collected_with(
        dataclasses.replace(shape, graph=graph), candidates, child_tip=tip
    )


_INFERRED_FAULT_CASES: typ.Final = (
    pytest.param(
        _CaseSpec(
            "merge listing",
            "merge listing failed",
            "merge",
            inferred=True,
            expected_tier=EvidenceTier.INFERRED,
        ),
        id="merge",
    ),
    pytest.param(
        _CaseSpec(
            "patch",
            "cumulative patch identification failed",
            "patch",
            inferred=True,
            expected_tier=EvidenceTier.INFERRED,
        ),
        id="patch",
    ),
    pytest.param(
        _CaseSpec(
            "prefix listing",
            "prefix listing failed",
            "prefix",
            inferred=True,
            expected_tier=EvidenceTier.INFERRED,
        ),
        id="prefix",
    ),
    pytest.param(
        _CaseSpec(
            "ancestry",
            "ancestry query failed",
            "ancestry",
            inferred=True,
            expected_tier=EvidenceTier.INFERRED,
        ),
        id="ancestry",
    ),
    pytest.param(
        _CaseSpec(
            "range listing",
            "range listing failed",
            "range",
            inferred=True,
            expected_tier=EvidenceTier.INFERRED,
        ),
        id="range",
    ),
)

_ATTESTED_FAULT_CASES: typ.Final = (
    pytest.param(
        _CaseSpec(
            "merge listing",
            "merge listing failed",
            "merge",
            inferred=False,
            expected_tier=EvidenceTier.ATTESTED,
        ),
        id="merge",
    ),
    pytest.param(
        _CaseSpec(
            "patch",
            "cumulative patch identification failed",
            "patch",
            inferred=False,
            expected_tier=EvidenceTier.ATTESTED,
        ),
        id="patch",
    ),
    pytest.param(
        _CaseSpec(
            "landing patch",
            "cumulative patch identification failed",
            "patch",
            inferred=False,
            expected_tier=None,
            landing=True,
        ),
        id="landing-patch",
    ),
    pytest.param(
        _CaseSpec(
            "prefix listing",
            "prefix listing failed",
            "prefix",
            inferred=False,
            expected_tier=EvidenceTier.ATTESTED,
        ),
        id="prefix",
    ),
    pytest.param(
        _CaseSpec(
            "ancestry",
            "ancestry query failed",
            "ancestry",
            inferred=False,
            expected_tier=EvidenceTier.ATTESTED,
        ),
        id="ancestry",
    ),
    pytest.param(
        _CaseSpec(
            "range listing",
            "range listing failed",
            "range",
            inferred=False,
            expected_tier=EvidenceTier.ATTESTED,
        ),
        id="range",
    ),
)


@pytest.mark.parametrize("spec", _INFERRED_FAULT_CASES)
def test_an_inferred_fault_does_not_outrank_attested(
    tmp_path: Path, spec: _CaseSpec
) -> None:
    """An inferred-candidate fault carries its tier and preserves attested answers."""
    collected = _build_case(_squashed_parent(tmp_path), spec)

    fault = _assert_preserved(collected, spec)
    assert fault.tier is spec.expected_tier, (
        f"the {spec.label} fault should carry the inferred candidate's tier"
    )


@pytest.mark.parametrize("spec", _ATTESTED_FAULT_CASES)
def test_an_attested_or_untiered_fault_makes_the_answer_indeterminate(
    tmp_path: Path, spec: _CaseSpec
) -> None:
    """A fault that can outrank an attested answer makes the result indeterminate."""
    collected = _build_case(_squashed_parent(tmp_path), spec)

    fault = _assert_indeterminate(collected, spec)
    assert fault.tier is spec.expected_tier, (
        f"the {spec.label} fault should carry the expected candidate tier"
    )


def test_a_commit_named_by_stronger_evidence_takes_its_strongest_tier(
    tmp_path: Path,
) -> None:
    """A commit named by two candidate kinds carries the stronger tier."""
    shape = _squashed_parent(tmp_path)
    graph = _FailingMergeListing(
        wheresat_graph.GitWheresatGraph(shape.repo), failing=(shape.boundary,)
    )
    collected = _collected_with(
        dataclasses.replace(shape, graph=graph),
        (_attested(shape.boundary), _inferred(shape.boundary)),
        child_tip=shape.boundary,
    )

    fault = _one_fault(collected, "merge listing failed", "merge listing")
    assert fault.tier is EvidenceTier.ATTESTED, (
        "the strongest kind naming the commit decides its merge fault tier"
    )


def _tree_fault_collected(
    shape: _SquashedParent, *, inferred: bool
) -> wheresat_facts.CollectedFacts:
    """Build facts whose single range fails to read a commit's tree."""
    tip = _commit_above(shape, "lead.txt", "lead")
    candidate = _inferred(shape.boundary) if inferred else _attested(shape.boundary)
    graph = _FailingTree(wheresat_graph.GitWheresatGraph(shape.repo), failing=tip)
    return _collected_with(
        dataclasses.replace(shape, graph=graph), (candidate,), child_tip=tip
    )


@pytest.mark.parametrize(
    ("inferred", "expected_tier"),
    [
        pytest.param(True, EvidenceTier.INFERRED, id="inferred"),
        pytest.param(False, EvidenceTier.ATTESTED, id="attested"),
    ],
)
def test_a_tree_fault_carries_the_candidate_tier(
    tmp_path: Path,
    *,
    inferred: bool,
    expected_tier: EvidenceTier,
) -> None:
    """A tree read failure inherits the tier of the candidate whose range it was."""
    collected = _tree_fault_collected(_squashed_parent(tmp_path), inferred=inferred)
    spec = _CaseSpec(
        "tree read",
        "tree read failed",
        "tree",
        inferred=inferred,
        expected_tier=expected_tier,
    )
    fault = (
        _assert_preserved(collected, spec)
        if inferred
        else _assert_indeterminate(collected, spec)
    )
    assert fault.tier is expected_tier, (
        f"the tree fault should carry the {expected_tier} candidate tier"
    )


def test_a_shared_landing_ancestry_fault_stays_untiered(tmp_path: Path) -> None:
    """A shared landing query has no candidate tier and stays conservative."""
    shape = _squashed_parent(tmp_path)
    graph = _FailingAncestry(
        wheresat_graph.GitWheresatGraph(shape.repo),
        failing={(shape.landed, shape.target)},
    )
    collected = _collected_with(
        dataclasses.replace(shape, graph=graph),
        (_attested(shape.boundary),),
        child_tip=shape.boundary,
    )
    spec = _CaseSpec(
        "shared landing ancestry",
        "ancestry query failed",
        "ancestry",
        inferred=False,
        expected_tier=None,
    )

    fault = _assert_indeterminate(collected, spec)
    assert fault.tier is None, (
        "a shared landing fault is not tied to any candidate's evidence tier"
    )


def test_an_overlapping_recorded_from_question_stays_untiered(
    tmp_path: Path,
) -> None:
    """An inferred candidate sharing recorded_from cannot tier that shared query."""
    shape = _squashed_parent(tmp_path)
    tip = _commit_above(shape, "lead.txt", "lead")
    graph = _FailingAncestry(
        wheresat_graph.GitWheresatGraph(shape.repo),
        failing={(shape.boundary, tip)},
    )
    collected = _collected_with(
        dataclasses.replace(shape, graph=graph),
        (_inferred(shape.boundary),),
        child_tip=tip,
        overrides=_RequestOverrides(recorded_from=shape.boundary),
    )
    spec = _CaseSpec(
        "overlapping recorded-from ancestry",
        "ancestry query failed",
        "ancestry",
        inferred=False,
        expected_tier=None,
    )

    fault = _assert_indeterminate(collected, spec)
    assert fault.tier is None, (
        "a pair used by the shared recorded-from query stays untiered"
    )


def test_an_overlapping_landing_question_stays_untiered(tmp_path: Path) -> None:
    """An inferred candidate sharing the landing pair cannot tier that shared query."""
    shape = _squashed_parent(tmp_path)
    graph = _FailingAncestry(
        wheresat_graph.GitWheresatGraph(shape.repo),
        failing={(shape.landed, shape.landed)},
    )
    collected = _collected_with(
        dataclasses.replace(shape, graph=graph),
        (_inferred(shape.landed),),
        child_tip=shape.landed,
        overrides=_RequestOverrides(target=shape.landed),
    )
    spec = _CaseSpec(
        "overlapping landing ancestry",
        "ancestry query failed",
        "ancestry",
        inferred=False,
        expected_tier=None,
    )

    fault = _assert_indeterminate(collected, spec)
    assert fault.tier is None, "a pair used by the shared landing query stays untiered"
