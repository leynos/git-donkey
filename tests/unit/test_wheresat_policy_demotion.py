"""What gate 8 does to a record whose integration superseded it.

A record is the only deliberate statement in the repository, so refusing its
claim must not throw it away. Gate 8 demotes the record's attested claim to
derived evidence naming the same commit, which is why corroboration can still
carry the boundary and why the gate is then reported as one that no longer
applies rather than as passed or failed.

Precedence among the evidence that remains is pinned in
``test_wheresat_policy_precedence``.
"""

from __future__ import annotations

from git_donkey.wheresat_records import (
    DerivedCandidate,
    Established,
    EvidenceKind,
    GateName,
)
from tests.unit.wheresat_candidates import (
    ANCHOR_SOURCE,
    FORK_POINT_SOURCE,
    RECORD_SOURCE,
    attested,
    derived,
)
from tests.unit.wheresat_helpers import (
    OLD_BASE,
    assessment_of,
    failed_gates,
)
from tests.unit.wheresat_variants import record_superseded, with_candidates


def test_a_record_a_later_integration_superseded_is_demoted_not_discarded() -> None:
    """Gate 8 refuses the record's claim, and corroboration can still serve.

    The record is the only deliberate statement in the repository, so refusing
    its claim must not throw it away: its commit becomes one derived candidate
    among the others, which is why a second source can still carry the boundary
    and why nothing attested remains in the support.
    """
    case = with_candidates(
        record_superseded(),
        attested(OLD_BASE, EvidenceKind.STACK_RECORD_BIRTH),
        derived(OLD_BASE, EvidenceKind.FORK_POINT, source=FORK_POINT_SOURCE),
    )
    assessment = assessment_of(case)

    assert isinstance(assessment, Established), (
        f"the fork point corroborates the demoted record's commit: {assessment!r}"
    )
    assert assessment.old_base == OLD_BASE, (
        "the demoted record's commit is still the commit the evidence names"
    )
    assert all(isinstance(one, DerivedCandidate) for one in assessment.support), (
        "the superseded record's attested claim is demoted, so nothing attested "
        "carries the boundary"
    )
    assert {one.source for one in assessment.support} == {
        RECORD_SOURCE,
        FORK_POINT_SOURCE,
    }, "both the demoted candidate and its corroborator are reported"
    assert not failed_gates(assessment), (
        "the gates an established boundary reports are the ones that carried it"
    )


def test_a_demotion_that_leaves_only_derived_evidence_is_not_a_refusal() -> None:
    """A record gate 8 demoted is read as derived evidence, whichever it was.

    Gate 8 refuses a record's attested claim without refusing the commit the
    record named, so what decides the boundary is INV-2b's rule over the
    evidence the demotion left. Two sources naming the same commit is what that
    rule asks for, so the boundary still establishes — as derived evidence. The
    report then has no supporter whose every applicable gate passed to read its
    conjunction from, and gate 8 is reported as what it became: a gate of an
    attested claim, which the evidence carrying this boundary no longer makes.
    Reading it as failed would print a refusal beside a boundary that holds;
    reading it as passed would say the record's claim was accepted.
    """
    case = with_candidates(
        record_superseded(),
        attested(OLD_BASE, EvidenceKind.STACK_RECORD_BIRTH),
        attested(
            OLD_BASE,
            EvidenceKind.STACK_RECORD_REFRESHED,
            source=ANCHOR_SOURCE,
        ),
    )
    assessment = assessment_of(case)

    assert isinstance(assessment, Established), (
        f"two sources named the same boundary: {assessment!r}"
    )
    assert all(isinstance(one, DerivedCandidate) for one in assessment.support), (
        "no attested claim survived gate 8, so nothing attested carries it"
    )
    assert {one.source for one in assessment.support} == {
        RECORD_SOURCE,
        ANCHOR_SOURCE,
    }, "both readings are reported as sources that carry the boundary"
    assert not failed_gates(assessment), (
        "the established result reports no applicable refusal at all"
    )
    superseded = [
        gate for gate in assessment.gates if gate.name is GateName.RECORD_NOT_SUPERSEDED
    ]
    assert len(superseded) == 1, (
        "the gates an established result reports are one candidate's — the one "
        f"that carried the boundary — not every supporter's: {superseded}"
    )
    assert not superseded[0].applicable, (
        "gate 8 no longer applies to the evidence the demotion left, so the "
        f"reported conjunction has no refusal in it: {superseded[0]}"
    )
