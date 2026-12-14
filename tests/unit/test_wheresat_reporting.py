"""Tests for what a ``git wheresat`` assessment reports about its evidence.

The policy tests in :mod:`tests.unit.test_wheresat_policy` pin which evidence
may establish a boundary and which of two candidates is preferred. This module
pins the other half of the same answer: once a run has established a boundary,
what does its result say? That the child's history is partitioned at the
boundary rather than merely listed, that each side carries its own
completeness, that the support reported is the evidence that carried the
verdict, and that the boundary is the commit the evidence names rather than the
target the child is replayed onto. The two subjects share a corpus but not a
question, which is why they are apart.
"""

from __future__ import annotations

import pytest

from git_donkey.wheresat_records import (
    Established,
    Establishing,
    EvidenceKind,
)
from tests.unit.wheresat_candidates import (
    FORK_POINT_SOURCE,
    attested,
    derived,
)
from tests.unit.wheresat_helpers import (
    CHILD_HISTORY,
    CHILD_WORK,
    INHERITED,
    OLD_BASE,
    TARGET,
    TRUNK,
    assessment_of,
    permissive,
)
from tests.unit.wheresat_variants import (
    truncated_history,
    truncated_replay_range,
    with_candidates,
)


def test_an_established_result_partitions_the_childs_history() -> None:
    """INV-6: the two halves are the child's history, cut at the boundary."""
    assessment = assessment_of(permissive())

    assert isinstance(assessment, Established), (
        "an all-passing run establishes the boundary"
    )
    assert assessment.included == CHILD_WORK, (
        "the included commits are the child's work above the boundary"
    )
    assert assessment.excluded == (INHERITED, TRUNK), (
        "the excluded commits are the rest of the child's history"
    )
    assert set(assessment.included) | set(assessment.excluded) == set(CHILD_HISTORY), (
        "the halves partition the history the run read, with nothing lost"
    )
    assert not assessment.included_truncated, "the run listed the whole range"
    assert not assessment.excluded_truncated, "and the whole history"


def test_a_range_cut_short_says_so() -> None:
    """A partition the run could not see the end of is not reported as whole."""
    assessment = assessment_of(truncated_replay_range())

    assert isinstance(assessment, Established), (
        "a range cut short is still a range that names the child's work"
    )
    assert assessment.included == CHILD_WORK, (
        "the included side is the child's work above the boundary, cut short or not"
    )
    assert assessment.included_truncated, "the included side was cut short"


def test_a_history_cut_short_says_so() -> None:
    """The excluded side carries its own completeness, separately."""
    assessment = assessment_of(truncated_history())

    assert isinstance(assessment, Established), (
        "a history cut short still names a boundary and still establishes"
    )
    assert assessment.excluded_truncated, "the excluded side was cut short"


@pytest.mark.parametrize(
    "support",
    [
        (attested(OLD_BASE),),
        (
            derived(OLD_BASE, EvidenceKind.MERGE_BASE),
            derived(OLD_BASE, EvidenceKind.FORK_POINT, source=FORK_POINT_SOURCE),
        ),
    ],
    ids=["attested", "two-derived-sources"],
)
def test_assess_reports_the_support_it_judged(
    support: tuple[Establishing, ...],
) -> None:
    """The support a result reports is the evidence that carried it."""
    case = with_candidates(permissive(), *support)

    assessment = assessment_of(case)

    assert isinstance(assessment, Established), (
        f"support {support!r} should establish the boundary it names"
    )
    assert set(assessment.support) == set(support), (
        "the result reports the candidates whose clearance carried it, in the "
        "canonical order that keeps the verdict independent of the order they "
        "were collected in"
    )
    assert assessment.support[0].commit == OLD_BASE, (
        "the canonical order starts at the commit the boundary is"
    )


def test_assess_reports_the_boundary_the_evidence_names() -> None:
    """The boundary is the commit the evidence names, not the child's tip."""
    assessment = assessment_of(permissive())

    assert isinstance(assessment, Established), (
        "the corpus establishes, so the boundary can be read"
    )
    assert assessment.old_base == OLD_BASE != TARGET, (
        "the boundary is the old base the evidence names, never the target the "
        "child is replayed onto"
    )
    assert assessment.durable_ref is None, (
        "the assessment does not know which ref the run will retain, so the "
        "command fills that in once the ref exists"
    )
