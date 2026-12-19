"""The one gate that reads what the replay range still holds.

A range that carries content the parent already landed would apply it a second
time, and a range that was never compared has not shown that it does not. The
two are different claims: an empty answer and a missing one must not be read
alike, which is the difference between a refusal and a boundary established on
a question that was never answered.

The gates about a parent's history and integration, and which of them apply,
are pinned in ``test_wheresat_policy_applicability``.
"""

from __future__ import annotations

from git_donkey.wheresat_records import GateName, Indeterminate, Unresolved
from tests.unit.wheresat_helpers import (
    CHILD_BELOW,
    assessment_of,
    failed_gates,
    undecided_gates,
)
from tests.unit.wheresat_variants import (
    blank_patch_identifier,
    range_carrying_landed_content,
    range_never_compared_with_the_landed_content,
    short,
)


def test_a_blank_patch_identifier_is_not_an_agreement() -> None:
    """A patch pipeline that produced nothing compared nothing.

    ``git patch-id`` prints nothing for a range that produces no patch, and a
    configured external diff driver makes it print nothing for every range. The
    missing identifier has to read as a question the run could not answer: a
    false agreement would refuse a sound boundary, and a false difference would
    wave through the landed work this gate exists to catch.
    """
    assessment = assessment_of(blank_patch_identifier())

    assert isinstance(assessment, Indeterminate), (
        "two blank identifiers are not an agreement, and reading them as a "
        "difference is no better"
    )
    assert undecided_gates(assessment) == (
        GateName.REPLAY_RANGE_EXCLUDES_LANDED_WORK,
    ), "the patch clause is the half of the gate that went unanswered"


def test_a_range_carrying_the_landed_content_is_refused() -> None:
    """The clause a rewritten parent leaves standing, and why it must.

    A parent rewritten before it was merged takes the parent head's reach away
    from the work the child inherited, so the clause that reads what the range
    still holds beside the head has nothing to say. The content does not move
    with an amend: the merge lands it, and the range that replays it would
    apply it a second time, which is what this clause refuses.
    """
    assessment = assessment_of(range_carrying_landed_content())

    assert isinstance(assessment, Unresolved), (
        "a range holding the content the parent already landed must be refused, "
        f"not reported as {assessment!r}"
    )
    assert failed_gates(assessment) == (GateName.REPLAY_RANGE_EXCLUDES_LANDED_WORK,), (
        "the refusal comes from the landed-work gate, and no other: "
        f"{failed_gates(assessment)}"
    )
    reason = next(
        gate.detail
        for gate in assessment.gates
        if gate.name is GateName.REPLAY_RANGE_EXCLUDES_LANDED_WORK
    )
    assert short(CHILD_BELOW) in reason, (
        f"the reason names the commit carrying that content: {reason}"
    )


def test_a_range_never_compared_is_not_a_range_with_no_match() -> None:
    """A comparison that was not made is not a comparison that found nothing.

    An empty answer and a missing one are the difference between "the range
    holds none of the landed content" and "nothing is known about what it
    holds", and reading the second as the first is how a boundary is
    established on a question that was never answered.
    """
    assessment = assessment_of(range_never_compared_with_the_landed_content())

    assert isinstance(assessment, Indeterminate), (
        "the range's content was never compared, so the boundary cannot be "
        f"established, yet the run reported {assessment!r}"
    )
    assert undecided_gates(assessment) == (
        GateName.REPLAY_RANGE_EXCLUDES_LANDED_WORK,
    ), "the clause that reads the comparison is the one left unanswered"
