"""The merge-listing fault tiers of ``git wheresat``'s graph facts.

A merge listing that Git cannot answer is a fault, and the tier it carries
decides whether it can overturn an established boundary. These cases build the
squash-merge shape and drive the assembled facts with graph doubles that fail a
merge listing for a chosen commit.
"""

from __future__ import annotations

import dataclasses
import typing as typ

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


def _collected_with(
    shape: _SquashedParent,
    candidates: tuple[
        wheresat_records.AttestedCandidate | wheresat_records.InferredCandidate, ...
    ],
    *,
    child_tip: str,
) -> wheresat_facts.CollectedFacts:
    """Return facts assembled for an explicit candidate set."""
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
            recorded_from=None,
        ),
    )


def test_an_inferred_only_merge_listing_fault_does_not_outrank_attested(
    tmp_path: Path,
) -> None:
    """A merge listing that failed only for an inferred candidate is weaker."""
    shape = _squashed_parent(tmp_path)
    tip = git_repo_helpers.commit_file(
        shape.repo, shape.root / "lead.txt", "lead", "Lead commit"
    )
    failing = dataclasses.replace(
        shape,
        graph=_FailingMergeListing(
            wheresat_graph.GitWheresatGraph(shape.repo), failing=(tip,)
        ),
    )
    collected = _collected_with(
        failing,
        (
            AttestedCandidate(
                commit=shape.boundary,
                kind=EvidenceKind.STACK_RECORD_BIRTH,
                source="stack record",
            ),
            InferredCandidate(
                commit=tip,
                kind=EvidenceKind.TREE_IDENTITY,
                source="tree identity",
            ),
        ),
        child_tip=tip,
    )

    merge_faults = [
        fault
        for fault in collected.faults
        if isinstance(fault, Fault) and "merge listing failed" in fault.reason
    ]
    assert len(merge_faults) == 1, f"one merge fault expected, got {collected.faults}"
    assert merge_faults[0].tier is EvidenceTier.INFERRED, (
        "an inferred candidate's merge listing fault is tagged inferred"
    )
    established = assessment_of(permissive())
    assert apply_collection_faults(established, collected.faults) is established, (
        "an inferred-only merge fault leaves an attested boundary established"
    )


def test_an_attested_merge_listing_fault_makes_the_answer_indeterminate(
    tmp_path: Path,
) -> None:
    """A merge listing that failed for an attested candidate can outrank it."""
    shape = _squashed_parent(tmp_path)
    failing = dataclasses.replace(
        shape,
        graph=_FailingMergeListing(
            wheresat_graph.GitWheresatGraph(shape.repo),
            failing=(shape.boundary,),
        ),
    )
    collected = _collected_with(
        failing,
        (
            AttestedCandidate(
                commit=shape.boundary,
                kind=EvidenceKind.STACK_RECORD_BIRTH,
                source="stack record",
            ),
        ),
        child_tip=shape.boundary,
    )

    established = assessment_of(permissive())
    forced = apply_collection_faults(established, collected.faults)
    assert forced is not established, (
        "an attested candidate's merge fault must force an indeterminate answer"
    )


def test_a_commit_named_by_stronger_evidence_takes_its_strongest_tier(
    tmp_path: Path,
) -> None:
    """A commit named by two candidate kinds carries the stronger tier."""
    shape = _squashed_parent(tmp_path)
    failing = dataclasses.replace(
        shape,
        graph=_FailingMergeListing(
            wheresat_graph.GitWheresatGraph(shape.repo),
            failing=(shape.boundary,),
        ),
    )
    collected = _collected_with(
        failing,
        (
            AttestedCandidate(
                commit=shape.boundary,
                kind=EvidenceKind.STACK_RECORD_BIRTH,
                source="stack record",
            ),
            InferredCandidate(
                commit=shape.boundary,
                kind=EvidenceKind.TREE_IDENTITY,
                source="tree identity",
            ),
        ),
        child_tip=shape.boundary,
    )

    merge_faults = [
        fault
        for fault in collected.faults
        if isinstance(fault, Fault) and "merge listing failed" in fault.reason
    ]
    assert len(merge_faults) == 1, f"one merge fault expected, got {collected.faults}"
    assert merge_faults[0].tier is EvidenceTier.ATTESTED, (
        "the strongest kind naming the commit decides its merge fault tier"
    )
