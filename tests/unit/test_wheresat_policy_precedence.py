"""Which of two candidates that could both serve answers.

An ambiguity is a refusal: the run does not choose the first candidate, and a
deliberate statement outranks computed evidence that names another commit.
Precedence decides between ranks and never between equals, so two corroborated
commits at one rank are refused, and a record that gate 8 demoted ranks with
its rival rather than above it.
"""

from __future__ import annotations

import dataclasses

import pytest

from git_donkey.wheresat_records import (
    Ancestry,
    Established,
    EvidenceKind,
    Indeterminate,
    Unresolved,
)
from tests.unit.wheresat_candidates import (
    FORK_POINT_SOURCE,
    MERGE_BASE_SOURCE,
    RECORD_SOURCE,
    SHARED_SOURCE,
    attested,
    derived,
)
from tests.unit.wheresat_helpers import (
    CHILD_TIP,
    LANDED,
    OLD_BASE,
    OTHER_BASE,
    assessment_of,
    permissive,
)
from tests.unit.wheresat_variants import (
    record_superseded,
    short,
    with_candidates,
)


def test_two_commits_that_could_both_serve_are_refused_rather_than_chosen() -> None:
    """An ambiguity is a refusal: the run does not choose the first candidate."""
    case = with_candidates(
        permissive(),
        attested(OLD_BASE, EvidenceKind.STACK_RECORD_BIRTH),
        attested(OTHER_BASE, EvidenceKind.SHARED_RECORD, source=SHARED_SOURCE),
    )
    assessment = assessment_of(case)

    assert isinstance(assessment, Unresolved), (
        "two commits that both clear every gate are an ambiguity, not an answer"
    )
    assert len(assessment.reasons) == 1, "one refusal states the ambiguity"
    reason = assessment.reasons[0]
    assert short(OLD_BASE) in reason, (
        f"the refusal must name the record's boundary, {short(OLD_BASE)}: {reason}"
    )
    assert short(OTHER_BASE) in reason, (
        f"the refusal must name the rival boundary, {short(OTHER_BASE)}, rather "
        f"than choosing between them: {reason}"
    )


def test_a_record_outranks_computed_evidence_naming_another_commit() -> None:
    """A deliberate statement answers over history that was computed for.

    This is the shape ``git wheresat`` exists for: the child was cut from a
    parent branch whose tip the record names, and the merge base with the trunk
    — corroborated by the fork point, so a genuine rival rather than a lone
    derived candidate — names the commit the parent itself started from. Both
    clear every gate the run can ask locally, and the record is the precedent
    ADR-006 ranks first, so the boundary is the record's commit rather than a
    refusal the user cannot act on.
    """
    case = with_candidates(
        permissive(),
        attested(OLD_BASE, EvidenceKind.STACK_RECORD_BIRTH),
        derived(OTHER_BASE, EvidenceKind.FORK_POINT, source=FORK_POINT_SOURCE),
        derived(OTHER_BASE, EvidenceKind.MERGE_BASE, source=MERGE_BASE_SOURCE),
    )
    assessment = assessment_of(case)

    assert isinstance(assessment, Established), (
        "the record answers where the computed evidence would only tie with it"
    )
    assert assessment.old_base == OLD_BASE, (
        "the boundary is the commit the deliberate statement named"
    )
    assert {one.commit for one in assessment.support} == {OLD_BASE}, (
        "the record's commit is the only commit that carried the boundary"
    )
    assert {one.source for one in assessment.support} == {RECORD_SOURCE}, (
        "and the record is the only source that named it"
    )


def test_two_computed_boundaries_are_still_an_ambiguity() -> None:
    """Precedence decides between ranks, and never between equals.

    With no deliberate statement in the corpus, two corroborated commits are as
    close to an answer as the evidence gets, and the run refuses: both commits
    are named by computations ``TIERS`` classes alike, so nothing ranks one of
    them above the other.
    """
    case = with_candidates(
        permissive(),
        derived(OLD_BASE, EvidenceKind.FORK_POINT, source=FORK_POINT_SOURCE),
        derived(OLD_BASE, EvidenceKind.MERGE_BASE, source=MERGE_BASE_SOURCE),
        derived(OTHER_BASE, EvidenceKind.FORK_POINT, source=FORK_POINT_SOURCE),
        derived(OTHER_BASE, EvidenceKind.MERGE_BASE, source=MERGE_BASE_SOURCE),
    )
    assessment = assessment_of(case)

    assert isinstance(assessment, Unresolved), (
        "two corroborated commits at one rank are an ambiguity, not an answer"
    )
    assert len(assessment.reasons) == 1, (
        "an ambiguity is one disagreement, not one line per candidate"
    )
    assert short(OLD_BASE) in assessment.reasons[0], (
        f"the refusal names one rival: {assessment.reasons[0]}"
    )
    assert short(OTHER_BASE) in assessment.reasons[0], (
        f"and the other: {assessment.reasons[0]}"
    )


def test_a_demoted_record_no_longer_outranks_the_evidence_that_superseded_it() -> None:
    """Gate 8's demotion is what keeps precedence from trusting a stale record.

    Both corpora hold one record naming one commit, one computed source naming
    the same commit, and a corroborated pair naming another. While the record's
    attested claim stands it is the strongest evidence in the run, so its commit
    answers; once gate 8 refuses that claim the record is derived evidence like
    the rest, both commits are corroborated equally, and the run refuses instead
    of reporting a boundary the superseding evidence disagrees with.
    """
    candidates = (
        attested(OLD_BASE, EvidenceKind.STACK_RECORD_BIRTH),
        derived(OLD_BASE, EvidenceKind.FORK_POINT, source=FORK_POINT_SOURCE),
        derived(OTHER_BASE, EvidenceKind.FORK_POINT, source=FORK_POINT_SOURCE),
        derived(OTHER_BASE, EvidenceKind.MERGE_BASE, source=MERGE_BASE_SOURCE),
    )
    standing = with_candidates(permissive(), *candidates)
    superseded = with_candidates(record_superseded(), *candidates)
    established = assessment_of(standing)
    refused = assessment_of(superseded)

    assert isinstance(established, Established), (
        "the record's commit answers while the record's claim stands"
    )
    assert established.old_base == OLD_BASE, (
        "while the record stands, the boundary is the commit it names"
    )
    assert isinstance(refused, Unresolved), (
        "a demoted record is derived evidence, so it ranks with its rival"
    )
    assert short(OLD_BASE) in refused.reasons[0], (
        f"the refusal names the record's commit: {refused.reasons[0]}"
    )
    assert short(OTHER_BASE) in refused.reasons[0], (
        f"and its rival: {refused.reasons[0]}"
    )


@pytest.mark.parametrize("rival", [OLD_BASE, OTHER_BASE])
@pytest.mark.parametrize("reverse", [False, True])
def test_pending_record_only_allows_independent_agreement(
    rival: str, *, reverse: bool
) -> None:
    """An unanswered attestation blocks a different equally ranked boundary."""
    case = permissive()
    answers = dict(case.facts.ancestry)
    answers[OLD_BASE, LANDED] = Ancestry.NOT_ANCESTOR
    case = dataclasses.replace(
        case, facts=dataclasses.replace(case.facts, ancestry=answers)
    )
    case = with_candidates(
        case,
        attested(OLD_BASE, EvidenceKind.STACK_RECORD_REFRESHED),
        attested(rival, EvidenceKind.SHARED_RECORD, source=SHARED_SOURCE),
    )
    if reverse:
        case = dataclasses.replace(case, candidates=tuple(reversed(case.candidates)))
    assessment = assessment_of(case)
    expected = Established if rival == OLD_BASE else Indeterminate
    assert isinstance(assessment, expected), assessment
    if isinstance(assessment, Indeterminate):
        cleared = next(
            reason for reason in assessment.reasons if reason.startswith(short(rival))
        )
        assert "attested" in cleared, cleared
        assert "rival" in cleared, cleared
        assert "derived" not in cleared, cleared


@pytest.mark.parametrize("corroborated", [False, True])
def test_pending_derived_rival_cannot_override_clear_attestation(
    *,
    corroborated: bool,
) -> None:
    """A pending computation leaves the stronger attested answer intact."""
    case = permissive()
    answers = dict(case.facts.ancestry)
    answers[OTHER_BASE, CHILD_TIP] = Ancestry.UNKNOWN
    candidates = (
        attested(OLD_BASE),
        derived(OTHER_BASE, EvidenceKind.FORK_POINT, source=FORK_POINT_SOURCE),
    )
    if corroborated:
        candidates += (derived(OTHER_BASE),)
    case = dataclasses.replace(
        case,
        facts=dataclasses.replace(case.facts, ancestry=answers),
        candidates=candidates,
    )
    assessment = assessment_of(case)
    assert isinstance(assessment, Established), assessment
    assert assessment.old_base == OLD_BASE, assessment


def test_pending_attestation_blocks_corroborated_derived_rival() -> None:
    """A possible stronger declaration prevents settling on computed history."""
    case = permissive()
    answers = dict(case.facts.ancestry)
    answers[OLD_BASE, LANDED] = Ancestry.NOT_ANCESTOR
    case = dataclasses.replace(
        case, facts=dataclasses.replace(case.facts, ancestry=answers)
    )
    case = with_candidates(
        case,
        attested(OLD_BASE, EvidenceKind.STACK_RECORD_REFRESHED),
        derived(OTHER_BASE, EvidenceKind.FORK_POINT, source=FORK_POINT_SOURCE),
        derived(OTHER_BASE),
    )
    assert isinstance(assessment_of(case), Indeterminate), (
        "The stronger pending record must block the rival"
    )
