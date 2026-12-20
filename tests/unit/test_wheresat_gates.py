"""The gate table ``git wheresat`` judges a candidate against.

The gates are a conjunction over named questions, so this suite is mostly a
table: one row per gate for a gate that answered against the candidate, one row
per gate for a gate that went unanswered, and one row in which nothing answered
against it at all. Every row is the same permissive case with a single answer
changed, which is what makes the table readable and what makes the claim it
supports checkable — the refusal can only be the gate under test.

A gate's own engine is a truth table in its turn: what an ancestry answer means
for a question that expects one polarity. That table is pinned here too, because
the gates about a parent's history are read through it, and an answer Git could
not give must never be read as a refusal (INV-5).

The assessment that reads these gates, and the policy it applies to the
candidates they judged, are pinned in ``test_wheresat_policy``.

"""

from __future__ import annotations

import dataclasses
import datetime as dt
import typing as typ

import pytest

from git_donkey.wheresat_gates import ancestry_outcome, gate_results, short_commit
from git_donkey.wheresat_records import (
    GATE_NAMES,
    Ancestry,
    Established,
    EvidenceKind,
    GateName,
    GateOutcome,
    Indeterminate,
    Unresolved,
)
from git_donkey.wheresat_run_policy import EXIT_CODES
from tests.unit.wheresat_candidates import attested
from tests.unit.wheresat_helpers import (
    BOUNDARY_PATCH,
    CHILD_BELOW,
    CHILD_CHANGE,
    CHILD_PATH,
    CHILD_TIP,
    LANDED,
    LANDED_CHANGE,
    LANDED_PATCH,
    LANDED_PATH,
    OLD_BASE,
    PARENT_GATES,
    REPLAY_RANGE,
    TARGET,
    Case,
    assessment_of,
    failed_gates,
    parent_pull_request,
    permissive,
    undecided_gates,
)
from tests.unit.wheresat_spoilers import (
    changed,
    spoiled,
    with_ancestry,
    with_landed_changes,
    with_prefix_changes,
    with_prefix_patches,
    with_recorded_from,
)

# What an ancestry answer means for a gate that expects one polarity. Every
# combination of the three answers and the two expectations is a row, and the
# unknown answer never becomes a refusal.
_ANCESTRY_TABLE = (
    (Ancestry.ANCESTOR, Ancestry.ANCESTOR, GateOutcome.PASSED),
    (Ancestry.ANCESTOR, Ancestry.NOT_ANCESTOR, GateOutcome.FAILED),
    (Ancestry.NOT_ANCESTOR, Ancestry.ANCESTOR, GateOutcome.FAILED),
    (Ancestry.NOT_ANCESTOR, Ancestry.NOT_ANCESTOR, GateOutcome.PASSED),
    (Ancestry.UNKNOWN, Ancestry.ANCESTOR, GateOutcome.INDETERMINATE),
    (Ancestry.UNKNOWN, Ancestry.NOT_ANCESTOR, GateOutcome.INDETERMINATE),
)

_EXPECTATIONS: typ.Final = (Ancestry.ANCESTOR, Ancestry.NOT_ANCESTOR)
"""The two polarities a gate can hold, which nothing in the table may omit."""


# The two gates a run that named no parent pull request never applies: the ones
# about the parent pull request itself, which are what :data:`PARENT_GATES`
# counts. It is deliberately not every gate such a run leaves out — the gate
# about the parent's integration is left out for a second reason, which
# :data:`_INAPPLICABLE_WITHOUT_PARENT` below is the set that states.
_ABSENT_PARENT_GATES = frozenset({
    GateName.PARENT_IDENTITY_MATCHES,
    GateName.PARENT_MERGED,
})


# The gates such a run leaves out of its conjunction: the two about the parent
# pull request itself and the one about its integration, which is judged only
# when a parent pull request put it in play. The gates about a parent's
# *history* are a different matter, because a head outlives the branch it named:
# a run holding one — from a tombstone — is judged against it, and a run holding
# both a head and an integration is judged on the range the two describe.
_INAPPLICABLE_WITHOUT_PARENT = frozenset({
    GateName.PARENT_IDENTITY_MATCHES,
    GateName.PARENT_MERGED,
    GateName.LANDED_REACHABLE_FROM_TARGET,
})


# A row that withholds one answer withholds it from every gate that reads it, so
# a row's unanswered gates are not always one gate: the replay range's listed
# contents are what "the range is not empty" counts *and* what "the range holds
# no landed work" subtracts the parent's view from, so a run that could not list
# the range could not answer either question about it.
_ALSO_UNANSWERED = {
    GateName.REPLAY_RANGE_NON_EMPTY: frozenset({
        GateName.REPLAY_RANGE_EXCLUDES_LANDED_WORK
    }),
}


_INDETERMINATE_STATUS: typ.Final = 3
"""The exit status a run reports when a question it needed went unanswered."""


_EXPECTED_GATE_NAMES: typ.Final = (
    GateName.PARENT_IDENTITY_MATCHES,
    GateName.PARENT_MERGED,
    GateName.LANDED_REACHABLE_FROM_TARGET,
    GateName.BOUNDARY_IS_ANCESTOR_OF_CHILD,
    GateName.REPLAY_RANGE_NON_EMPTY,
    GateName.PARENT_HISTORY_INTACT,
    GateName.REPLAY_RANGE_EXCLUDES_LANDED_WORK,
    GateName.RECORD_NOT_SUPERSEDED,
)
"""The eight gates, in the order the procedure lists them.

Written as a named expectation rather than into the assertion below: the pin is
a long list of enum members, and a name with a docstring states what is being
pinned where a snapshot would move it out of the file that reads as the
decision record.
"""


def test_the_gate_names_are_the_procedures_gates_in_order() -> None:
    """The eight gates, and the order every report lists them in, are fixed."""
    assert GATE_NAMES == _EXPECTED_GATE_NAMES, (
        "the gates and their order are the ones the decision record fixes"
    )
    assert len(_ABSENT_PARENT_GATES) == PARENT_GATES, (
        "the gates about a parent pull request are the two the case exercises"
    )


@pytest.mark.parametrize(
    ("observed", "expect", "outcome"),
    _ANCESTRY_TABLE,
    ids=[
        f"{observed.value}-expecting-{expect.value}"
        for observed, expect, _ in _ANCESTRY_TABLE
    ],
)
def test_ancestry_outcome_is_a_truth_table(
    observed: Ancestry,
    expect: Ancestry,
    outcome: GateOutcome,
) -> None:
    """An ancestry answer becomes the outcome its expectation demands."""
    assert ancestry_outcome(observed, expect=expect) is outcome, (
        f"{observed.value} answered against an expectation of {expect.value} "
        f"must be read as {outcome.value}"
    )


def test_the_ancestry_table_covers_every_answer_and_expectation() -> None:
    """The table above is every combination, not a sample of them."""
    covered = {(observed, expect) for observed, expect, _ in _ANCESTRY_TABLE}
    expected = {(observed, expect) for observed in Ancestry for expect in _EXPECTATIONS}
    assert covered == expected, (
        "every answer is exercised against both expectations, so a row the "
        f"table lost is not hidden by a row it repeats: {sorted(map(str, covered))}"
    )


def test_every_applicable_gate_passing_establishes_the_boundary() -> None:
    """INV-4's all-passed row: a conjunction with nothing against it holds."""
    case = permissive()
    assessment = assessment_of(case)

    assert isinstance(assessment, Established), (
        f"nothing answered against the boundary, yet it was not established: "
        f"{assessment!r}"
    )
    assert assessment.old_base == OLD_BASE, (
        "the established boundary is the commit the evidence named"
    )
    assert tuple(assessment.support) == case.candidates, (
        "the establishing candidate is reported as the boundary's support"
    )
    assert not failed_gates(assessment), "no applicable gate answered against it"
    assert not undecided_gates(assessment), "no applicable gate went unanswered"
    assert tuple(gate.name for gate in assessment.gates) == GATE_NAMES, (
        "every gate is reported, in the order the procedure lists them"
    )
    assert {
        gate.name for gate in assessment.gates if not gate.applicable
    } == _INAPPLICABLE_WITHOUT_PARENT, (
        "a run that named no parent pull request never consulted one, so the "
        "gates about the parent pull request and its integration do not apply "
        "and are reported as such"
    )


def test_a_replay_prefix_that_applies_the_landed_patch_refuses() -> None:
    """A prefix of the range re-applying the landed work is landed work.

    The three whole-range checks all miss the case review reproduced: a child
    range that inherits the old parent's ``a`` beside its own ``c`` reaches none
    of the rewritten head, its cumulative patch is ``a`` plus ``c`` rather than
    ``a``, and no commit carries the landed tree ``a`` plus ``b``. A prefix of
    that range — ``a`` alone — applies exactly the landed patch, and the gate
    must refuse rather than pass on three whole-range non-matches.
    """
    case = changed(with_prefix_patches(REPLAY_RANGE, (LANDED_PATCH, BOUNDARY_PATCH)))
    assessment = assessment_of(case)

    assert not isinstance(assessment, Established), (
        "a range whose prefix applies the landed patch must not establish a "
        f"boundary: {assessment!r}"
    )
    assert GateName.REPLAY_RANGE_EXCLUDES_LANDED_WORK in failed_gates(assessment), (
        f"the refusal must be gate 7: {failed_gates(assessment)}"
    )


def test_a_linear_child_range_still_passes_the_prefix_check() -> None:
    """The control: no prefix applies the landed patch, so the gate passes.

    Without this the prefix check could refuse every range and still pass the
    case above.
    """
    case = changed(with_prefix_patches(REPLAY_RANGE, ("c" * 40, "d" * 40)))
    assessment = assessment_of(case)

    assert isinstance(assessment, Established), (
        "a range whose every prefix differs from the landed patch is clear: "
        f"{assessment!r}"
    )
    assert not failed_gates(assessment), (
        f"no gate should answer against it: {failed_gates(assessment)}"
    )


def test_a_prefix_with_no_patch_is_a_non_match_not_an_unknown() -> None:
    """A prefix whose cumulative diff is empty changes nothing, so it cannot match.

    ``git patch-id`` answers nothing only when the diff is empty — the prefix's
    tree equals its base's — so there is no patch to match the landed one. The
    run did compare it, and its path changes are an empty mapping, so the clause
    treats it as a non-match rather than as a question it failed to put.
    """
    case = changed(
        dataclasses.replace(
            with_prefix_patches(REPLAY_RANGE, (None, BOUNDARY_PATCH)),
            prefix_changes={
                **dataclasses.replace(
                    with_prefix_patches(REPLAY_RANGE, (None, BOUNDARY_PATCH))
                ).prefix_changes,
                REPLAY_RANGE: ({}, {CHILD_PATH: CHILD_CHANGE}),
            },
        )
    )
    assessment = assessment_of(case)

    assert isinstance(assessment, Established), (
        f"a range whose only odd prefix is a no-op is still clear: {assessment!r}"
    )


def test_a_blank_prefix_identifier_is_a_non_match_too() -> None:
    """A blank identifier is the same absence as ``None``, read the same way."""
    case = changed(with_prefix_patches(REPLAY_RANGE, ("", BOUNDARY_PATCH)))
    assessment = assessment_of(case)

    assert isinstance(assessment, Established), (
        f"a blank identifier applies no patch either: {assessment!r}"
    )


def test_a_prefix_reapplying_the_landing_path_change_refuses() -> None:
    """A prefix making the landing's exact change to a path refuses the range.

    This is the mixed-work shape: the prefix's patch identifier differs from
    the landing's because the prefix also carries child work, so the whole
    patch comparison misses it. The path comparison sees the landing's exact
    before and after states for the same path and fails the gate.
    """
    case = changed(
        dataclasses.replace(
            with_prefix_changes(
                REPLAY_RANGE, ({LANDED_PATH: LANDED_CHANGE}, {CHILD_PATH: CHILD_CHANGE})
            ),
            landed_changes={LANDED_PATH: LANDED_CHANGE},
        )
    )
    assessment = assessment_of(case)

    assert not isinstance(assessment, Established), (
        "a prefix re-applying the landing's path change must not establish: "
        f"{assessment!r}"
    )
    assert GateName.REPLAY_RANGE_EXCLUDES_LANDED_WORK in failed_gates(assessment), (
        f"the refusal must be gate 7: {failed_gates(assessment)}"
    )


def test_a_prefix_changing_a_landed_path_differently_is_indeterminate() -> None:
    """A prefix overlapping a landed path in an unproven way is not cleared."""
    amended = dataclasses.replace(
        LANDED_CHANGE,
        before=LANDED_CHANGE.before,
        after=("100644", "f" * 40),
    )
    case = changed(
        dataclasses.replace(
            with_prefix_changes(
                REPLAY_RANGE, ({LANDED_PATH: amended}, {CHILD_PATH: CHILD_CHANGE})
            ),
            landed_changes={LANDED_PATH: LANDED_CHANGE},
        )
    )
    assessment = assessment_of(case)

    assert not isinstance(assessment, Established), (
        f"an ambiguous overlap must not establish a boundary: {assessment!r}"
    )
    assert GateName.REPLAY_RANGE_EXCLUDES_LANDED_WORK in undecided_gates(assessment), (
        f"gate 7 must be unanswered: {undecided_gates(assessment)}"
    )


def test_a_prefix_building_on_the_landed_path_state_passes() -> None:
    """A prefix starting from the state the landing produced is safe."""
    built_on = dataclasses.replace(LANDED_CHANGE, before=LANDED_CHANGE.after)
    case = changed(
        dataclasses.replace(
            with_prefix_changes(
                REPLAY_RANGE, ({LANDED_PATH: built_on}, {CHILD_PATH: CHILD_CHANGE})
            ),
            landed_changes={LANDED_PATH: LANDED_CHANGE},
        )
    )
    assessment = assessment_of(case)

    assert isinstance(assessment, Established), (
        f"a prefix building on the landed content is clear: {assessment!r}"
    )


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            changed(with_landed_changes(None)), id="missing-landed-path-evidence"
        ),
        pytest.param(
            changed(with_prefix_changes(REPLAY_RANGE, None)),
            id="missing-prefix-path-evidence",
        ),
    ],
)
def test_missing_path_evidence_is_indeterminate(case: Case) -> None:
    """Without either path read the prefix clause cannot clear a range."""
    assessment = assessment_of(case)

    assert not isinstance(assessment, Established), (
        f"missing path evidence must not establish a boundary: {assessment!r}"
    )
    assert GateName.REPLAY_RANGE_EXCLUDES_LANDED_WORK in undecided_gates(assessment), (
        f"gate 7 must be unanswered: {undecided_gates(assessment)}"
    )


def test_an_unchecked_range_is_indeterminate_not_clear() -> None:
    """A range beyond the window was never scanned, which is not a pass.

    A question not put to Git is not a negative answer, so the gate reports
    that it could not tell rather than that the range is clear.
    """
    case = changed(with_prefix_patches(REPLAY_RANGE, None))
    assessment = assessment_of(case)

    assert not isinstance(assessment, Established), (
        f"an unscanned range must not establish a boundary: {assessment!r}"
    )
    assert GateName.REPLAY_RANGE_EXCLUDES_LANDED_WORK in undecided_gates(assessment), (
        f"gate 7 must be unanswered: {undecided_gates(assessment)}"
    )


@pytest.mark.parametrize("gate", GATE_NAMES)
def test_one_gate_failing_alone_refuses_the_boundary(gate: GateName) -> None:
    """INV-4: the boundary holds only while every applicable gate passes.

    Each row spoils exactly one gate and leaves the rest of the permissive case
    alone, so the refusal has to be that gate rather than an accident of the
    example, and the reason has to name it.
    """
    case = spoiled(gate, GateOutcome.FAILED)
    assessment = assessment_of(case)

    assert isinstance(assessment, Unresolved), (
        f"{gate.value} answering against the candidate must refuse the "
        f"boundary, not report {assessment!r}"
    )
    assert failed_gates(assessment) == (gate,), (
        f"only {gate.value} was spoilt, but these gates answered against the "
        f"candidate: {failed_gates(assessment)}"
    )
    assert any(gate.value in reason for reason in assessment.reasons), (
        f"the refusal must name {gate.value}: {assessment.reasons}"
    )


@pytest.mark.parametrize("gate", GATE_NAMES)
def test_one_gate_unanswered_is_never_read_as_an_answer(gate: GateName) -> None:
    """INV-5: a gate without an answer refuses the answer, not the candidate.

    The distinction is the whole of the third verdict: a question Git could not
    answer is no more a yes than it is a no, so the run reports that it could
    not tell and exits with the indeterminate status rather than with the status
    that means "no boundary established".
    """
    case = spoiled(gate, GateOutcome.INDETERMINATE)
    assessment = assessment_of(case)

    assert isinstance(assessment, Indeterminate), (
        f"{gate.value} going unanswered must not be read as a refusal, yet the "
        f"run reported {assessment!r}"
    )
    assert not failed_gates(assessment), (
        f"no gate answered against the candidate, but these did: "
        f"{failed_gates(assessment)}"
    )
    unanswered = {gate} | _ALSO_UNANSWERED.get(gate, frozenset())
    assert set(undecided_gates(assessment)) == unanswered, (
        f"only {gate.value}, and the gates that read the same answer, were left "
        f"unanswered, but these went unanswered: {undecided_gates(assessment)}"
    )
    assert EXIT_CODES[Indeterminate] == _INDETERMINATE_STATUS, (
        "the run exits with what it could tell"
    )
    assert any(gate.value in reason for reason in assessment.reasons), (
        f"the report must say which question went unanswered: {assessment.reasons}"
    )


# The two ancestry questions gate 8 reads, and the facts that leave each for Git
# to answer: the birth tip the record names against the child's own history, and
# the boundary the record attests against the parent's integration. The
# permissive case answers both, so each row is that case with one question put
# and not answered — which is what Git reports by answering nothing, and not by
# answering no.
_UNANSWERED_GATE_8_QUESTIONS: typ.Final = (
    pytest.param(
        changed(with_recorded_from(CHILD_BELOW, Ancestry.UNKNOWN)),
        f"Git could not answer whether {short_commit(CHILD_BELOW)} is an ancestor "
        f"of {short_commit(CHILD_TIP)}",
        id="the-birth-tip-the-record-names",
    ),
    pytest.param(
        changed(with_ancestry((OLD_BASE, LANDED), Ancestry.UNKNOWN)),
        f"Git could not answer whether {short_commit(OLD_BASE)} is an ancestor of "
        f"{short_commit(LANDED)}",
        id="the-boundary-the-record-attests",
    ),
)


@pytest.mark.parametrize(("case", "detail"), _UNANSWERED_GATE_8_QUESTIONS)
def test_gate_eight_reports_the_ancestry_it_could_not_answer(
    case: Case,
    detail: str,
) -> None:
    """An unanswered question about a record is reported as unanswered.

    Gate 8 asks Git two things: whether the tip the record was written from is
    still on the child's history, and whether the parent's integration still
    holds the boundary the record attests. Git answering neither is not the
    parent having moved on — a run that says the record was overtaken has
    asserted a rewrite of the parent's history that it never learned of. Both
    questions are put the same way, so both have to say the same thing when
    there is no answer: that the question went unanswered, and which pair of
    commits it was put about.
    """
    assessment = assessment_of(case)

    assert isinstance(assessment, Indeterminate), (
        f"a question Git could not answer is not a refusal: {assessment!r}"
    )
    reported = [
        gate for gate in assessment.gates if gate.name is GateName.RECORD_NOT_SUPERSEDED
    ]
    assert len(reported) == 1, f"the assessment reports gate 8 exactly once: {reported}"
    assert reported[0].outcome is GateOutcome.INDETERMINATE, (
        "the unanswered question is the one gate 8 reports, yet it took "
        f"{reported[0].outcome.value}"
    )
    assert reported[0].detail == detail, (
        f"gate 8 must report the question Git could not answer: {reported[0].detail}"
    )


@pytest.mark.parametrize(
    ("snapshot", "included", "later", "verdict"),
    [
        (TARGET, Ancestry.ANCESTOR, Ancestry.NOT_ANCESTOR, Established),
        (CHILD_BELOW, Ancestry.NOT_ANCESTOR, Ancestry.ANCESTOR, Indeterminate),
        (None, Ancestry.UNKNOWN, Ancestry.UNKNOWN, Indeterminate),
        (CHILD_BELOW, Ancestry.NOT_ANCESTOR, Ancestry.NOT_ANCESTOR, Indeterminate),
    ],
)
def test_squash_order_controls_record_eligibility(
    snapshot: str | None,
    included: Ancestry,
    later: Ancestry,
    verdict: type[Established | Unresolved | Indeterminate],
) -> None:
    """An old target cannot prove whether refresh preceded integration."""
    case = permissive()
    answers = dict(case.facts.ancestry)
    answers[OLD_BASE, LANDED] = Ancestry.NOT_ANCESTOR
    if snapshot is not None:
        answers[LANDED, snapshot] = included
        answers[snapshot, LANDED] = later
    facts = dataclasses.replace(case.facts, ancestry=answers, recorded_target=snapshot)
    candidate = attested(OLD_BASE, EvidenceKind.STACK_RECORD_REFRESHED)
    result = assessment_of(
        dataclasses.replace(case, facts=facts, candidates=(candidate,))
    )

    assert isinstance(result, verdict), result


@pytest.mark.parametrize(
    ("observed", "merged", "outcome"),
    [
        (
            dt.datetime(2026, 9, 1, 9, 29, tzinfo=dt.UTC),
            dt.datetime(2026, 9, 1, 9, 30, tzinfo=dt.UTC),
            GateOutcome.FAILED,
        ),
        (
            dt.datetime(2026, 9, 1, 9, 31, tzinfo=dt.UTC),
            dt.datetime(2026, 9, 1, 9, 30, tzinfo=dt.UTC),
            GateOutcome.PASSED,
        ),
        (
            dt.datetime(2026, 9, 1, 9, 30, microsecond=900000, tzinfo=dt.UTC),
            dt.datetime(2026, 9, 1, 9, 30, tzinfo=dt.UTC),
            GateOutcome.INDETERMINATE,
        ),
        (
            None,
            dt.datetime(2026, 9, 1, 9, 30, tzinfo=dt.UTC),
            GateOutcome.INDETERMINATE,
        ),
        (
            dt.datetime(2026, 9, 1, 9, 29, tzinfo=dt.UTC),
            None,
            GateOutcome.INDETERMINATE,
        ),
    ],
)
def test_only_strict_utc_observation_orders_integration(
    observed: dt.datetime | None,
    merged: dt.datetime | None,
    outcome: GateOutcome,
) -> None:
    """Typed forge and refresh observations use conservative second precision."""
    case = permissive()
    answers = dict(case.facts.ancestry)
    answers[OLD_BASE, LANDED] = Ancestry.NOT_ANCESTOR
    case = dataclasses.replace(
        case,
        facts=dataclasses.replace(
            case.facts, ancestry=answers, recorded_at=observed, recorded_until=observed
        ),
        parent=dataclasses.replace(parent_pull_request(), merge_instant=merged),
        candidates=(attested(OLD_BASE),),
    )
    gates = gate_results(case.request, case.candidates[0], case.facts, case.parent)
    gate = next(one for one in gates if one.name is GateName.RECORD_NOT_SUPERSEDED)
    assert gate.outcome is outcome, gate


def test_overlapping_refresh_interval_keeps_gate_pending() -> None:
    """An integration during a blocked refresh has no strict chronological order."""
    case = permissive()
    answers = dict(case.facts.ancestry)
    answers[OLD_BASE, LANDED] = Ancestry.NOT_ANCESTOR
    facts = dataclasses.replace(
        case.facts,
        ancestry=answers,
        recorded_at=dt.datetime(2026, 9, 1, 9, 29, tzinfo=dt.UTC),
        recorded_until=dt.datetime(2026, 9, 1, 9, 31, tzinfo=dt.UTC),
    )
    gates = gate_results(case.request, attested(OLD_BASE), facts, parent_pull_request())
    gate = next(one for one in gates if one.name is GateName.RECORD_NOT_SUPERSEDED)
    assert gate.outcome is GateOutcome.INDETERMINATE, "overlap cannot demote the record"
