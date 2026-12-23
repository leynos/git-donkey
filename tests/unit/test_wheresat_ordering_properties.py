"""Property tests for refresh ordering and competing boundary evidence.

Hypothesis varies identities, graph answers, UTC observations and candidate
orderings to check Gate 8 and the assessment precedence policy across corpora.
The gate table in ``git_donkey.wheresat_gates`` receives domain values from the
candidate and case fixtures in ``wheresat_candidates`` and ``wheresat_helpers``.
Readable fixed examples remain in the gate and policy unit suites.
"""

from __future__ import annotations

import dataclasses
import datetime as dt

from hypothesis import given
from hypothesis import strategies as st

from git_donkey.wheresat_gates import gate_results
from git_donkey.wheresat_ordering import integration_time_outcome
from git_donkey.wheresat_records import (
    Ancestry,
    Established,
    EvidenceKind,
    GateName,
    GateOutcome,
    Indeterminate,
)
from tests.unit.wheresat_candidates import attested, derived
from tests.unit.wheresat_helpers import (
    LANDED,
    OLD_BASE,
    OTHER_BASE,
    assessment_of,
    parent_pull_request,
    permissive,
)


@given(
    target=st.one_of(
        st.none(),
        st.integers(min_value=0, max_value=2**160 - 1).map(
            lambda value: f"{value:040x}"
        ),
    ),
    included=st.sampled_from(Ancestry),
)
def test_only_included_integration_clears_refresh_order(
    target: str | None,
    included: Ancestry,
) -> None:
    """Arbitrary target identities and ancestry answers cannot invent chronology."""
    case = permissive()
    answers = dict(case.facts.ancestry)
    answers[OLD_BASE, LANDED] = Ancestry.NOT_ANCESTOR
    if target is not None:
        answers[LANDED, target] = included
    facts = dataclasses.replace(case.facts, ancestry=answers, recorded_target=target)
    gates = gate_results(case.request, attested(OLD_BASE), facts, case.parent)
    gate = next(one for one in gates if one.name is GateName.RECORD_NOT_SUPERSEDED)
    expected = (
        GateOutcome.PASSED
        if target == LANDED or (target is not None and included is Ancestry.ANCESTOR)
        else GateOutcome.INDETERMINATE
    )
    assert gate.outcome is expected, gate


@given(
    same_boundary=st.booleans(),
    attested_rival=st.booleans(),
    order=st.permutations((0, 1, 2)),
)
def test_pending_attestation_controls_generated_rival_corpus(
    *,
    same_boundary: bool,
    attested_rival: bool,
    order: tuple[int, ...],
) -> None:
    """Pending same-tier or stronger rivals block every candidate ordering."""
    case = permissive()
    answers = dict(case.facts.ancestry)
    answers[OLD_BASE, LANDED] = Ancestry.NOT_ANCESTOR
    rival = OLD_BASE if same_boundary else OTHER_BASE
    support = (
        attested(rival, EvidenceKind.SHARED_RECORD)
        if attested_rival
        else derived(rival, EvidenceKind.FORK_POINT)
    )
    candidates = (attested(OLD_BASE), support, derived(rival))
    case = dataclasses.replace(
        case,
        candidates=tuple(candidates[index] for index in order),
        facts=dataclasses.replace(case.facts, ancestry=answers),
    )
    assessment = assessment_of(case)
    assert isinstance(assessment, Established if same_boundary else Indeterminate), (
        assessment
    )


@given(
    second=st.integers(min_value=0, max_value=86400),
    offset=st.integers(min_value=-1, max_value=1),
)
def test_utc_chronology_requires_distinct_seconds(second: int, offset: int) -> None:
    """Generated observation times order forge events only across whole seconds."""
    observed = dt.datetime(2026, 9, 1, tzinfo=dt.UTC) + dt.timedelta(seconds=second)
    merged = observed + dt.timedelta(seconds=offset)
    case = permissive()
    answers = dict(case.facts.ancestry)
    answers[OLD_BASE, LANDED] = Ancestry.NOT_ANCESTOR
    facts = dataclasses.replace(
        case.facts, ancestry=answers, recorded_at=observed, recorded_until=observed
    )
    gates = gate_results(
        case.request,
        attested(OLD_BASE),
        facts,
        parent_pull_request(merged_at=merged.isoformat()),
    )
    actual = next(one for one in gates if one.name is GateName.RECORD_NOT_SUPERSEDED)
    expected = {
        -1: GateOutcome.PASSED,
        0: GateOutcome.INDETERMINATE,
        1: GateOutcome.FAILED,
    }
    assert actual.outcome is expected[offset], actual


@given(
    second=st.integers(min_value=0, max_value=86400),
    duration=st.integers(min_value=0, max_value=5),
    offset=st.integers(min_value=-2, max_value=7),
)
def test_only_disjoint_events_order_against_refresh_intervals(
    second: int,
    duration: int,
    offset: int,
) -> None:
    """Generated waiting intervals keep every overlapping integration pending."""
    start = dt.datetime(2026, 9, 1, tzinfo=dt.UTC) + dt.timedelta(seconds=second)
    end = start + dt.timedelta(seconds=duration)
    merged = start + dt.timedelta(seconds=offset)
    expected = GateOutcome.INDETERMINATE
    if offset < 0:
        expected = GateOutcome.PASSED
    elif offset > duration:
        expected = GateOutcome.FAILED
    assert integration_time_outcome(start, end, merged) is expected, (
        "only events strictly outside the refresh interval have an ordering"
    )
    if offset >= 0:
        assert (
            integration_time_outcome(start, None, merged) is GateOutcome.INDETERMINATE
        ), "a start-only legacy record has no bound proving a later integration"
