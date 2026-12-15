"""What may establish a boundary, and what may corroborate it.

A deliberate statement -- a stack record, a shared record, a fetched pull
request head -- establishes on its own. Computed evidence establishes only when
two independent sources agree, and is counted by the method that produced the
answer rather than by the label each question is reported under. Inferred
evidence never establishes, whatever corroborates it, and never disqualifies an
attested answer it sits beside.

What a run does with the gates it collected, once a candidate is before it, is
pinned in the sibling policy suites.
"""

from __future__ import annotations

from git_donkey.wheresat_policy import may_establish
from git_donkey.wheresat_records import (
    EvidenceKind,
)
from tests.unit.wheresat_candidates import (
    FORK_POINT_SOURCE,
    MERGE_BASE_SOURCE,
    PARENT_MERGE_BASE_SOURCE,
    PATCH_SOURCE,
    TREE_SOURCE,
    attested,
    derived,
    inferred,
)
from tests.unit.wheresat_helpers import (
    OLD_BASE,
    REQUIRED_SOURCES,
)


def test_one_attested_candidate_may_establish() -> None:
    """A record or a pull request head names the boundary by a deliberate act."""
    assert may_establish((attested(OLD_BASE),)), (
        "one attested candidate is enough to serve as the boundary"
    )


def test_a_lone_derived_candidate_may_not_establish() -> None:
    """Computed evidence alone is a guess, however plausible it looks."""
    assert not may_establish((derived(OLD_BASE),)), (
        "INV-2b: the merge base or fork point alone never establishes"
    )


def test_two_independent_derived_sources_may_establish() -> None:
    """Two sources that disagree about how to be wrong corroborate each other."""
    support = (
        derived(OLD_BASE, EvidenceKind.MERGE_BASE),
        derived(
            OLD_BASE,
            EvidenceKind.FORK_POINT,
            source=FORK_POINT_SOURCE,
        ),
    )

    assert len({one.kind for one in support}) >= REQUIRED_SOURCES, (
        "the corpus is the case with independent sources"
    )
    assert may_establish(support), (
        "derived evidence establishes when independent sources agree"
    )


def test_two_answers_from_one_rung_may_not_establish() -> None:
    """One method asked twice is not corroboration, however the questions differ.

    The merge-base rung puts two questions — one about the target, one about the
    parent's head — and it is the second that a rebased child leaves answering
    at all. When the child's line was rewritten, its old parent tip becomes
    unreachable and both questions collapse onto the same trunk commit, so a run
    that counted the two answers as two sources would establish that commit and
    offer to replay the parent's already-landed work from it. What makes them
    one source is that they are one method, and it is counted by the kind rather
    than by the label each question is reported under.
    """
    support = (
        derived(OLD_BASE, EvidenceKind.MERGE_BASE, source=MERGE_BASE_SOURCE),
        derived(
            OLD_BASE,
            EvidenceKind.MERGE_BASE,
            source=PARENT_MERGE_BASE_SOURCE,
        ),
    )

    assert len({one.source for one in support}) == REQUIRED_SOURCES, (
        "the corpus is the case whose two answers are worded differently"
    )
    assert len({one.kind for one in support}) == 1, (
        "and they are one method of observation between them"
    )
    assert not may_establish(support), (
        "two answers from one rung are one answer, however they are labelled"
    )


def test_the_same_derived_observation_twice_may_not_establish() -> None:
    """The same answer reported twice is not corroboration either."""
    support = (
        derived(OLD_BASE, EvidenceKind.MERGE_BASE),
        derived(OLD_BASE, EvidenceKind.MERGE_BASE, source=MERGE_BASE_SOURCE),
    )

    assert len({one.source for one in support}) == 1, (
        "the corpus is the case with a single source string"
    )
    assert not may_establish(support), "one source read twice is one source"


def test_inferred_evidence_never_establishes() -> None:
    """Content that matches names two commits more often than it names one."""
    support = (
        inferred(OLD_BASE, EvidenceKind.TREE_IDENTITY, source=TREE_SOURCE),
        inferred(OLD_BASE, EvidenceKind.PATCH_IDENTITY, source=PATCH_SOURCE),
    )

    assert not may_establish(support), (
        "INV-2: inferred evidence never establishes a boundary, whatever "
        "corroborates it"
    )


def test_inferred_evidence_does_not_disqualify_an_attested_answer() -> None:
    """A weak statement beside a strong one is ignored rather than fatal."""
    support = (attested(OLD_BASE), inferred(OLD_BASE))

    assert may_establish(support), (
        "one attested candidate establishes; inferred evidence neither adds to "
        "nor subtracts from the answer"
    )
