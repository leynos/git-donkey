"""The fixed tables the boundary decision record states.

Two tables decide answers no case can change: which tier each kind of evidence
holds, and what exit status each verdict reports. They are read here as the
record states them, because a change to either is a change to the contract the
whole suite weighs evidence against.

What may be established from that evidence is pinned in
``test_wheresat_policy_establish``; what a run does with the gates it collected
is in the sibling policy suites.
"""

from __future__ import annotations

from git_donkey.wheresat_records import (
    TIERS,
    Established,
    EvidenceKind,
    EvidenceTier,
    Indeterminate,
    Unresolved,
)
from git_donkey.wheresat_run_policy import EXIT_CODES, EXIT_USAGE

# The tier of every evidence kind, as the boundary decision record fixes it.
_EXPECTED_TIERS = {
    EvidenceKind.STACK_RECORD_BIRTH: EvidenceTier.ATTESTED,
    EvidenceKind.STACK_RECORD_REFRESHED: EvidenceTier.ATTESTED,
    EvidenceKind.SHARED_RECORD: EvidenceTier.ATTESTED,
    EvidenceKind.PULL_REQUEST_HEAD: EvidenceTier.ATTESTED,
    EvidenceKind.MERGE_BASE: EvidenceTier.DERIVED,
    EvidenceKind.FORK_POINT: EvidenceTier.DERIVED,
    EvidenceKind.TREE_IDENTITY: EvidenceTier.INFERRED,
    EvidenceKind.PATCH_IDENTITY: EvidenceTier.INFERRED,
}


def test_the_evidence_tiers_match_the_boundary_decision_record() -> None:
    """Which kinds of evidence may establish a boundary is decided in one table."""
    assert TIERS == _EXPECTED_TIERS, (
        "a kind whose tier changes changes what may establish a boundary"
    )
    assert set(TIERS) == set(EvidenceKind), (
        "every evidence kind has a tier, and no tier is stated for a kind that "
        "cannot occur"
    )


def test_the_exit_status_table_matches_the_decision_record() -> None:
    """Each verdict has its own status, and no verdict shares the usage status."""
    assert {Established: 0, Unresolved: 1, Indeterminate: 3} == EXIT_CODES, (
        "the verdict is what the exit status reports"
    )
    assert EXIT_USAGE not in set(EXIT_CODES.values()), (
        "a usage or credential failure is not one of the verdicts"
    )
