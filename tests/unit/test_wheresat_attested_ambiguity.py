"""Preserve an attested tie when integration demonstrably preceded refresh.

Exercise fact assembly, assessment and fault precedence together. A graph
double lets two boundaries pass the parent-history gate in one replay range,
which a linear parent history would prevent. All range and patch comparisons
still use real Git. The refresh target alone is unavailable.
"""

from __future__ import annotations

import datetime as dt
import typing as typ

from git_donkey import stack_store, wheresat_collect, wheresat_facts, wheresat_policy
from git_donkey.wheresat_errors import WheresatGraphError
from git_donkey.wheresat_faults import apply_collection_faults
from git_donkey.wheresat_graph import GitWheresatGraph
from git_donkey.wheresat_heads import ParentHead
from git_donkey.wheresat_records import (
    Ancestry,
    AttestedCandidate,
    BoundaryRequest,
    EvidenceKind,
    Unresolved,
)
from tests.unit.test_wheresat_facts import _CHILD, _squashed_parent
from tests.unit.test_wheresat_facts_merge_faults import _commit_above
from tests.unit.wheresat_helpers import DEFAULT_WINDOW, parent_pull_request
from tests.unit.wheresat_variants import short

if typ.TYPE_CHECKING:
    from pathlib import Path


def _tied_inputs(
    tmp_path: Path,
) -> tuple[wheresat_collect.CollectionContext, wheresat_collect.CollectedEvidence]:
    """Build the real replay range and the scripted competing attestation."""
    shape = _squashed_parent(tmp_path)
    rival = _commit_above(shape, "one", "first")
    tip = _commit_above(shape, "two", "second")
    missing = "f" * 40

    class TiedGraph(GitWheresatGraph):
        """Script the rival's eligibility and an unavailable historical target."""

        def is_ancestor(self, ancestor: str, descendant: str) -> Ancestry:
            """Supply two attested answers and delegate the remaining graph reads."""
            if (ancestor, descendant) == (rival, shape.parent_head):
                return Ancestry.ANCESTOR
            if (ancestor, descendant) == (shape.landed, missing):
                message = "historical refresh target unavailable"
                raise WheresatGraphError(message)
            return super().is_ancestor(ancestor, descendant)

    parent = parent_pull_request(head_sha=shape.parent_head, landed=shape.landed)
    head = ParentHead(shape.parent_head, ref=None)
    request = BoundaryRequest(
        branch=_CHILD,
        child_tip=tip,
        target=shape.target,
        parent=parent.identity,
        deep=False,
        heuristic_window=DEFAULT_WINDOW,
        offline=False,
    )
    context = wheresat_collect.CollectionContext(
        request=request,
        target_ref=None,
        parent=parent,
        graph=TiedGraph(shape.repo),
        records=stack_store.GitStackRecordReader(shape.repo),
        parent_head=head,
    )
    assert parent.merge_instant is not None, "the fixture needs a known integration"
    start = parent.merge_instant + dt.timedelta(seconds=1)
    evidence = wheresat_collect.CollectedEvidence(
        candidates=(
            AttestedCandidate(
                commit=shape.boundary,
                kind=EvidenceKind.STACK_RECORD_REFRESHED,
                source="record",
            ),
            AttestedCandidate(
                commit=rival, kind=EvidenceKind.SHARED_RECORD, source="shared"
            ),
        ),
        parent_head=head,
        recorded_from=tip,
        recorded_target=missing,
        recorded_at=start,
        recorded_until=start + dt.timedelta(seconds=1),
    )
    return context, evidence


def test_unreadable_historical_target_preserves_attested_tie(tmp_path: Path) -> None:
    """An irrelevant target read must not turn a known tie into uncertainty."""
    context, evidence = _tied_inputs(tmp_path)
    collected = wheresat_facts.assemble_facts(context, evidence)
    assessment = wheresat_policy.assess(
        context.request, evidence.candidates, collected.facts, context.parent
    )
    verdict = apply_collection_faults(assessment, collected.faults)
    assert isinstance(verdict, Unresolved), verdict
    for candidate in evidence.candidates:
        assert short(candidate.commit) in verdict.reasons[0], verdict.reasons
