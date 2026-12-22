"""Keep refresh-order uncertainty observable without exposing domain values.

Exercise the real Gate 8 decision and its assessment-observation adapter with
incomplete and overlapping UTC observations. The query planner shares the pure
chronology decision but only chooses questions, leaving the gate verdict to
the assessment. No fixture here reaches a Git repository or reads a clock.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import typing as typ

import pytest

from git_donkey import wheresat_collect, wheresat_observation, wheresat_records
from git_donkey.wheresat_ancestry import ordering_questions
from git_donkey.wheresat_gates import gate_results
from git_donkey.wheresat_ordering import integration_time_uncertainty
from tests.unit.test_wheresat_writes import _context
from tests.unit.wheresat_candidates import attested
from tests.unit.wheresat_helpers import (
    LANDED,
    OLD_BASE,
    TARGET,
    parent_pull_request,
    permissive,
)

if typ.TYPE_CHECKING:
    from tests.observability_helpers import RecordingRecorder

_START = dt.datetime(2026, 9, 1, 9, 29, tzinfo=dt.UTC)
_END = dt.datetime(2026, 9, 1, 9, 31, tzinfo=dt.UTC)


@pytest.mark.parametrize(
    ("end", "label"),
    [(None, "refresh_order_incomplete"), (_END, "refresh_order_overlapping")],
)
def test_gate_ordering_uncertainty_has_a_bounded_assessment_label(
    end: dt.datetime | None,
    label: str,
    recording_recorder: RecordingRecorder,
) -> None:
    """The observation names the unknown-order cause without report text."""
    case = permissive()
    ancestry = {
        **case.facts.ancestry,
        (OLD_BASE, LANDED): wheresat_records.Ancestry.NOT_ANCESTOR,
    }
    facts = dataclasses.replace(
        case.facts, ancestry=ancestry, recorded_at=_START, recorded_until=end
    )
    gates = gate_results(case.request, attested(OLD_BASE), facts, parent_pull_request())
    pending = tuple(
        one
        for one in gates
        if one.name is wheresat_records.GateName.RECORD_NOT_SUPERSEDED
    )
    assert pending[0].outcome is wheresat_records.GateOutcome.INDETERMINATE, pending
    wheresat_observation.observe_assessment(
        wheresat_records.Indeterminate(
            (attested(OLD_BASE),), pending, ("private report detail",)
        )
    )
    assert recording_recorder.error_kinds("boundary_assessment") == [label], (
        "Gate 8 exposes a fixed uncertainty cause"
    )
    assert not recording_recorder.unbounded_values(), (
        "all labels belong to fixed vocabularies"
    )
    assert not recording_recorder.leaked_details((OLD_BASE, LANDED, "private")), (
        "no report detail or commit identity reaches the recorder"
    )


@pytest.mark.parametrize("before_refresh", [False, True])
def test_pure_query_planner_reuses_chronology_only_to_select_questions(
    *, before_refresh: bool
) -> None:
    """A proven earlier integration needs no target query or gate-side I/O."""
    merged = _START - dt.timedelta(minutes=1) if before_refresh else _END
    context = dataclasses.replace(
        _context(),
        parent=dataclasses.replace(parent_pull_request(), merge_instant=merged),
    )
    evidence = wheresat_collect.CollectedEvidence(
        candidates=(attested(OLD_BASE),),
        parent_head=None,
        recorded_from=OLD_BASE,
        recorded_target=TARGET,
        recorded_at=_START,
        recorded_until=_END,
    )
    answers = {(OLD_BASE, LANDED): wheresat_records.Ancestry.NOT_ANCESTOR}
    original = dict(answers)
    questions = ordering_questions(context.parent, evidence, answers)
    assert bool(questions) is (not before_refresh), (
        "chronology only controls target-query necessity"
    )
    assert answers == original, (
        "the planner neither mutates answers nor performs graph queries"
    )


@pytest.mark.parametrize(
    ("start", "end", "merged", "reason"),
    [
        (None, _END, _END, "incomplete"),
        (_START, None, _END, "incomplete"),
        (_START, _END, None, "incomplete"),
        (_END, _START, _START, "incomplete"),
        (_START, _END, _START, "overlapping"),
        (_START, _END, _END + dt.timedelta(seconds=1), None),
        (_START, None, _START - dt.timedelta(seconds=1), None),
    ],
)
def test_uncertainty_reason_follows_the_shared_chronology_decision(
    start: dt.datetime | None,
    end: dt.datetime | None,
    merged: dt.datetime | None,
    reason: str | None,
) -> None:
    """Only missing or overlapping observations name an uncertainty cause."""
    assert integration_time_uncertainty(start, end, merged) == reason, (
        "diagnostic reasons agree with the existing strict-order decision"
    )
