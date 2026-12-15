"""Which gates a run asks, and what an unanswered or failed one means.

Applicability is decided from what the run was asked, not from what answered: a
run that named a parent is judged on the questions about that parent, and a run
that named none leaves them outside the conjunction rather than failing them.
An unanswered gate is never read as an answer (INV-5), and a candidate a gate
refused is not one awaiting an answer, so a silent gate beside a refusal does
not make the run indeterminate.

The landed-work gate's own answers are pinned in
``test_wheresat_policy_landed_work``.
"""

from __future__ import annotations

from git_donkey.wheresat_records import (
    Established,
    GateName,
    Indeterminate,
    Unresolved,
)
from tests.unit.wheresat_helpers import (
    assessment_of,
    failed_gates,
    undecided_gates,
)
from tests.unit.wheresat_variants import (
    parented_without_head,
    parented_without_landed,
    refused_with_an_unanswered_gate,
    unconsulted_parent,
    without_landed,
    without_parent_head,
)


def test_a_named_parent_that_could_not_be_resolved_refuses_to_establish() -> None:
    """A parent the run set out to consult and could not is not absent.

    Applicability is decided from what the run was asked, so the gates about the
    parent stay in the conjunction and go unanswered; the boundary is then not
    established on the questions that were never put.
    """
    assessment = assessment_of(unconsulted_parent())

    assert isinstance(assessment, Indeterminate), (
        "a parent the run named but could not resolve must not establish"
    )
    assert undecided_gates(assessment) == (
        GateName.PARENT_IDENTITY_MATCHES,
        GateName.PARENT_MERGED,
    ), "the gates about the parent are the ones that could not be answered"
    assert not failed_gates(assessment), (
        "nothing answered against the candidate: the parent simply was not read"
    )


def test_a_parent_a_run_consulted_leaves_its_history_gates_unanswered() -> None:
    """A parent the run set out to consult is judged on what it could not read.

    The gates about a parent's history are applicable because the run asked
    about that parent, not because an answer arrived: a run that consulted a
    parent and recovered no head has left a question unanswered, and a boundary
    cannot be established out of the record alone while a question about the
    parent the record names is still open.
    """
    assessment = assessment_of(parented_without_head())

    assert isinstance(assessment, Indeterminate), (
        "the parent's history cannot be judged without its head"
    )
    assert set(undecided_gates(assessment)) == {
        GateName.PARENT_HISTORY_INTACT,
        GateName.REPLAY_RANGE_EXCLUDES_LANDED_WORK,
    }, "the gates that read the parent head are the ones left unanswered"


def test_a_parent_a_run_consulted_leaves_its_landed_work_gates_unanswered() -> None:
    """An integration the run cannot resolve is a question, not a yes."""
    assessment = assessment_of(parented_without_landed())

    assert isinstance(assessment, Indeterminate), (
        "landed work cannot be excluded without naming the commit it landed in"
    )
    assert set(undecided_gates(assessment)) == {
        GateName.LANDED_REACHABLE_FROM_TARGET,
        GateName.REPLAY_RANGE_EXCLUDES_LANDED_WORK,
    }, "the gates that read the integration commit are the ones left unanswered"


def test_a_run_that_named_no_parent_leaves_the_parent_gates_out() -> None:
    """A local run is judged on the questions it put, not on ones it did not.

    This is what makes the local-only answer possible: with no parent pull
    request, no parent head, and no integration in play, the gates about a
    parent are not applicable — still reported, so the count stays visible, but
    outside the conjunction — and the record's boundary can be established.
    """
    assessment = assessment_of(without_parent_head())

    assert isinstance(assessment, Established), (
        "a parentless run establishes from the evidence it has, rather than "
        "refusing over questions it never put"
    )
    assert {gate.name for gate in assessment.gates if not gate.applicable} == {
        GateName.PARENT_IDENTITY_MATCHES,
        GateName.PARENT_MERGED,
        GateName.LANDED_REACHABLE_FROM_TARGET,
        GateName.PARENT_HISTORY_INTACT,
        GateName.REPLAY_RANGE_EXCLUDES_LANDED_WORK,
    }, "the gates about the parent that left nothing behind are the ones left out"


def test_a_parent_head_that_survives_still_judges_the_boundary() -> None:
    """A recovered head is checked against, even with no integration in play.

    A tombstone is enough to judge the boundary's place on the parent's
    history, and it is why gate 6 applies to a local run whose parent branch is
    gone: the record says where the child was cut from, and the tombstone says
    what the parent was, so the two can be read against each other without a
    forge.
    """
    assessment = assessment_of(without_landed())

    assert isinstance(assessment, Established), (
        "the parent's head is recovered, so the boundary is judged against it"
    )
    assert GateName.PARENT_HISTORY_INTACT not in {
        gate.name for gate in assessment.gates if not gate.applicable
    }, "the parent-history gate is applicable whenever a head is known"
    assert {gate.name for gate in assessment.gates if not gate.applicable} == {
        GateName.PARENT_IDENTITY_MATCHES,
        GateName.PARENT_MERGED,
        GateName.LANDED_REACHABLE_FROM_TARGET,
        GateName.REPLAY_RANGE_EXCLUDES_LANDED_WORK,
    }, "and the gates about a forge and an integration are the ones left out"


def test_a_refused_candidate_does_not_make_the_run_indeterminate() -> None:
    """A candidate a gate refused is not one awaiting an answer.

    A boundary off the child's history is refused by gate 4 and can also leave
    gate 7 unanswered. The candidate could never serve whatever gate 7 said, so
    the question's silence is not something the verdict rested on. Reading it
    as pending would report "could not tell" and exit ``3`` where the evidence
    actually supports a refusal, which exits ``1`` (ADR-006).
    """
    assessment = assessment_of(refused_with_an_unanswered_gate())

    assert GateName.REPLAY_RANGE_EXCLUDES_LANDED_WORK in undecided_gates(assessment), (
        "gate 7 really is unanswered in this case, or the test proves nothing"
    )
    assert GateName.BOUNDARY_IS_ANCESTOR_OF_CHILD in failed_gates(assessment), (
        "and gate 4 is what refused the candidate"
    )
    assert isinstance(assessment, Unresolved), (
        "a refused candidate cannot make the run indeterminate"
    )
    assert assessment.reasons, "the refusal still says why the candidate failed"
