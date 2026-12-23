"""Bounded observations recorded by a ``git wheresat`` run.

The run adapter decides *what* happened; this module turns those outcomes into
the recorder's vocabulary. It owns the operation names and the mapping from the
domain's failure classes to the recorder's error kinds, so the coordinator does
not carry observability constants beside its resolution, fetch, and write
steps.
"""

from __future__ import annotations

import typing as typ

from git_donkey import observability, wheresat_records
from git_donkey.wheresat_run_policy import ERROR_VERDICT, VERDICT_WORDS

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey.wheresat_errors import FailureClass
    from git_donkey.wheresat_parents import ParentIdentification

_ASSESSMENT: typ.Final[observability.Operation] = "boundary_assessment"
"""Operation a completed assessment is recorded under."""

_PARENT_IDENTIFICATION: typ.Final[observability.Operation] = "parent_identification"
"""Operation the ladder's answer about the parent is recorded under."""

_COLLECTION: typ.Final[observability.Operation] = "evidence_collection"
"""Operation every collection rung's answer is recorded under."""

_ERROR_KINDS: typ.Final[cabc.Mapping[FailureClass, observability.ErrorKind]] = {
    "graph_read_failed": "git_command_error",
    "shallow_history": "shallow_history",
    "stack_record_malformed": "stack_record_malformed",
    "forge_read_failed": "github_api_error",
    "credential_unavailable": "credential_unavailable",
    "search_incomplete": "search_incomplete",
}
"""The recorder's label for each failure class the boundary search reports.

The domain names a failure class in its own vocabulary; this is the one place
it is turned into the recorder's, so the two sets are checked against each other
by the typechecker instead of by a comment.
"""

_VERDICT_OUTCOMES: typ.Final[cabc.Mapping[type, observability.Outcome]] = {
    wheresat_records.Established: "success",
    wheresat_records.Unresolved: "declined",
    wheresat_records.Indeterminate: "unavailable",
}
"""Bounded outcome each verdict is recorded as.

The verdict is an outcome of the run and not a failure of it: a refusal is a
legitimate answer about the evidence, which is why it is recorded as
``declined`` rather than as a failure, and only a question the repository could
not answer is recorded as ``unavailable``.
"""


def observe_assessment(assessment: wheresat_records.Assessment) -> None:
    """Record the bounded observation for a completed assessment.

    Parameters
    ----------
    assessment : wheresat_records.Assessment
        Assessment whose verdict type selects the bounded outcome and verdict
        word: established, unresolved, or indeterminate.

    """
    observability.get_recorder().record(
        observability.Observation(
            operation=_ASSESSMENT,
            outcome=_VERDICT_OUTCOMES[type(assessment)],
            verdict=VERDICT_WORDS[type(assessment)],
            error_kind=_ordering_error_kind(assessment.gates),
        )
    )


def observe_parent(identified: ParentIdentification) -> None:
    """Record the ladder's answer about the parent, once per walk.

    Parameters
    ----------
    identified : ParentIdentification
        Ladder answer carrying its bounded outcome and, when the walk failed,
        the domain failure class mapped to the recorder's error kind.

    """
    error_kind = (
        _ERROR_KINDS[identified.error_kind]
        if identified.error_kind is not None
        else None
    )
    observability.get_recorder().record(
        observability.Observation(
            operation=_PARENT_IDENTIFICATION,
            outcome=identified.outcome,
            error_kind=error_kind,
        )
    )


def observe_collection(
    outcomes: cabc.Sequence[wheresat_records.RungOutcome],
) -> None:
    """Record one bounded observation per collection rung, in the order asked.

    Parameters
    ----------
    outcomes : collections.abc.Sequence[wheresat_records.RungOutcome]
        Candidate and shared collection answers, each carrying its evidence
        kind, outcome, and optional domain failure class.

    """
    recorder = observability.get_recorder()
    for rung in outcomes:
        error_kind = (
            _ERROR_KINDS[rung.error_kind] if rung.error_kind is not None else None
        )
        recorder.record(
            observability.Observation(
                operation=_COLLECTION,
                outcome=rung.outcome,
                error_kind=error_kind,
                evidence_tier=wheresat_records.TIERS[rung.kind].value,
            )
        )


def observe_failure() -> None:
    """Record the bounded observation for a run that could not start.

    Only the label is recorded — never the message, the branch, the path, or
    any URL the refusal may name: the message is written to the envelope or
    standard error where a person reads it, and the record carries the bounded
    class of the refusal alone.
    """
    observability.get_recorder().record(
        observability.Observation(
            operation=_ASSESSMENT,
            outcome="failure",
            verdict=ERROR_VERDICT,
            error_kind="usage_refusal",
        )
    )


def _ordering_error_kind(
    gates: cabc.Sequence[wheresat_records.GateResult],
) -> observability.ErrorKind | None:
    """Map typed uncertainty without reading report text or private values."""
    reasons = {gate.ordering_uncertainty for gate in gates}
    if "incomplete" in reasons:
        return "refresh_order_incomplete"
    if "overlapping" in reasons:
        return "refresh_order_overlapping"
    return None
