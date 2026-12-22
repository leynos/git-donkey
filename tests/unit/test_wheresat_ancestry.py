"""Specify pure ancestry plans independently of graph execution.

These examples preserve question order, strongest candidate tiers and shared
fault scope through deduplication. Ordering plans use completed answers only;
repository effects and fault translation remain covered by the facts suites.
"""

from __future__ import annotations

import dataclasses

import pytest

from git_donkey.wheresat_ancestry import (
    AncestryQuestion,
    initial_questions,
    ordering_questions,
)
from git_donkey.wheresat_collect import CollectedEvidence
from git_donkey.wheresat_heads import ParentHead
from git_donkey.wheresat_records import Ancestry, EvidenceTier
from tests.unit.wheresat_candidates import attested, derived
from tests.unit.wheresat_helpers import (
    CHILD_TIP,
    LANDED,
    OLD_BASE,
    OTHER_BASE,
    PARENT_HEAD,
    TARGET,
    parent_pull_request,
    permissive,
)


def test_initial_questions_preserve_order_and_candidate_fault_tiers() -> None:
    """Repeated evidence asks one pair with the supplied strongest tier."""
    evidence = CollectedEvidence(
        candidates=(derived(OLD_BASE), attested(OLD_BASE), derived(OTHER_BASE)),
        parent_head=ParentHead(PARENT_HEAD, None),
        recorded_from=None,
    )
    tiered = ((OLD_BASE, EvidenceTier.ATTESTED), (OTHER_BASE, EvidenceTier.DERIVED))
    questions = initial_questions(
        permissive().request, parent_pull_request(), evidence, tiered
    )
    assert questions[:2] == tuple(
        AncestryQuestion(commit, CHILD_TIP, tier) for commit, tier in tiered
    ), "each distinct candidate is asked against the child in evidence order"
    assert questions[2:4] == tuple(
        AncestryQuestion(commit, PARENT_HEAD, tier) for commit, tier in tiered
    ), "the parent-head phase retains the strongest candidate fault tier"
    assert questions[4:] == (
        AncestryQuestion(LANDED, TARGET),
        AncestryQuestion(OLD_BASE, LANDED, EvidenceTier.ATTESTED),
    ), "shared landing precedes record-only queries without duplicate pairs"


@pytest.mark.parametrize("shared_first", [False, True])
def test_shared_pairs_remain_untiered_in_either_discovery_order(
    *, shared_first: bool
) -> None:
    """A shared query failure must never inherit a candidate's tier."""
    request = permissive().request
    parent = parent_pull_request(landed=OLD_BASE)
    if shared_first:
        request = dataclasses.replace(request, target=OLD_BASE)
    evidence = CollectedEvidence(
        candidates=(attested(OLD_BASE),),
        parent_head=None,
        recorded_from=OLD_BASE,
    )
    questions = initial_questions(
        request, parent, evidence, ((OLD_BASE, EvidenceTier.ATTESTED),)
    )
    right = OLD_BASE if shared_first else CHILD_TIP
    pair = tuple(one for one in questions if (one.left, one.right) == (OLD_BASE, right))
    assert pair == (AncestryQuestion(OLD_BASE, right),), (
        "a repeated shared pair keeps its first position and conservative fault scope"
    )
    assert questions[int(shared_first)] == pair[0], (
        "deduplication retains the first pair's position"
    )


def test_no_parent_or_record_metadata_adds_no_speculative_questions() -> None:
    """Only a known candidate has an ancestry question without shared state."""
    evidence = CollectedEvidence((derived(OLD_BASE),), None, None)
    assert initial_questions(
        permissive().request, None, evidence, ((OLD_BASE, EvidenceTier.DERIVED),)
    ) == (AncestryQuestion(OLD_BASE, CHILD_TIP, EvidenceTier.DERIVED),), (
        "absent parent and recorded state do not create extra queries"
    )


@pytest.mark.parametrize(
    ("answer", "already_asked", "expected"),
    [
        (Ancestry.ANCESTOR, False, False),
        (Ancestry.UNKNOWN, False, False),
        (Ancestry.NOT_ANCESTOR, True, False),
        (Ancestry.NOT_ANCESTOR, False, True),
    ],
)
def test_ordering_questions_require_an_excluded_record_and_an_unasked_target(
    answer: Ancestry, *, already_asked: bool, expected: bool
) -> None:
    """Unknown and already answered pairs never trigger redundant reads."""
    evidence = CollectedEvidence(
        (attested(OLD_BASE), attested(OTHER_BASE)),
        None,
        OLD_BASE,
        recorded_target=TARGET,
    )
    answers = {(OLD_BASE, LANDED): answer}
    if already_asked:
        answers[LANDED, TARGET] = Ancestry.UNKNOWN
    original = dict(answers)
    questions = ordering_questions(parent_pull_request(), evidence, answers)
    wanted = (
        (
            AncestryQuestion(
                LANDED, TARGET, boundaries=tuple(sorted((OLD_BASE, OTHER_BASE)))
            ),
        )
        if expected
        else ()
    )
    assert questions == wanted, (
        "only excluded records need a new shared target question"
    )
    assert answers == original, "planning never changes completed graph answers"
