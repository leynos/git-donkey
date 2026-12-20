"""Refresh evidence encoding and translation at the Git storage boundary.

Exercise legacy, reserved, malformed and UTC-bearing evidence values through
``stack_record_evidence`` and ``stack_record_git.record_fields``. Reconcile
the translated fields with the pure domain model to keep adapter round trips
and malformed-record outcomes consistent with the production store.
"""

from __future__ import annotations

import datetime as dt

import pytest

from git_donkey import stack_record_git, stack_records
from git_donkey.stack_record_evidence import (
    REFRESH_IN_PROGRESS,
    encode_refresh_evidence,
)

_SEED = "0" * 40
_OTHER = "1" * 40


def _fields(*, evidence: str) -> stack_records.RecordFields:
    """Translate a complete stored record into classified domain fields."""
    return stack_record_git.record_fields({
        "stackParent": stack_record_git.render_parent(
            stack_records.StackParent("parent", None)
        ),
        "stackBase": _SEED,
        "stackBaseRecordedFrom": _OTHER,
        "stackBaseEvidence": evidence,
    })


def test_an_abbreviated_refresh_target_is_malformed() -> None:
    """A stored target cannot depend on the current object database."""
    fields = _fields(evidence=f"{stack_records.EVIDENCE_REFRESHED}@abcd")
    result = stack_records.reconcile("child", fields, _SEED, branch_exists=True)
    assert isinstance(result, stack_records.RecordMalformed), result


@pytest.mark.parametrize(
    ("kind", "target"),
    [(stack_records.EVIDENCE_REFRESHED, _OTHER), ("legacy-evidence", None)],
)
def test_refresh_evidence_codec_round_trips(kind: str, target: str | None) -> None:
    """Storage encoding and the shared parser retain the complete evidence."""
    fields = _fields(evidence=encode_refresh_evidence(kind, target))
    record = stack_records.reconcile("child", fields, _SEED, branch_exists=True)
    assert isinstance(record, stack_records.StackRecord), record
    assert (record.evidence, record.recorded_target) == (kind, target), record


@pytest.mark.parametrize(
    "observed", ["", "broken", "2026-09-01T10:00:00", "2026-09-01T10:00:00+01:00"]
)
def test_refresh_time_requires_aware_utc(observed: str) -> None:
    """Malformed and local clock values cannot become chronology evidence."""
    encoded = f"{stack_records.EVIDENCE_REFRESHED}@{_OTHER}@{observed}"
    result = stack_records.reconcile(
        "child", _fields(evidence=encoded), _SEED, branch_exists=True
    )
    assert isinstance(result, stack_records.RecordMalformed), result


def test_refresh_observation_codec_round_trip() -> None:
    """The observation clock survives persistence together with the target."""
    observed = dt.datetime(2026, 9, 1, 9, 30, tzinfo=dt.UTC)
    encoded = encode_refresh_evidence(
        stack_records.EVIDENCE_REFRESHED, _OTHER, observed
    )
    record = stack_records.reconcile(
        "child", _fields(evidence=encoded), _SEED, branch_exists=True
    )
    assert isinstance(record, stack_records.StackRecord), record
    assert record.recorded_at == observed, record


@pytest.mark.parametrize("completion", ["broken", "2026-09-01T09:29:00Z"])
def test_invalid_completion_bound_is_malformed(completion: str) -> None:
    """An invalid or reversed interval never becomes usable chronological evidence."""
    encoded = f"stack-record-refreshed@{_OTHER}@2026-09-01T09:30:00Z@{completion}"
    result = stack_records.reconcile(
        "child", _fields(evidence=encoded), _SEED, branch_exists=True
    )
    assert isinstance(result, stack_records.RecordMalformed), result


def test_pending_publication_is_explicitly_malformed() -> None:
    """The reserved marker cannot be mistaken for unclassified usable evidence."""
    result = stack_records.reconcile(
        "child", _fields(evidence=REFRESH_IN_PROGRESS), _SEED, branch_exists=True
    )
    assert isinstance(result, stack_records.RecordMalformed), result
    assert "publication is in progress" in result.reason, result


def test_primary_record_publishes_evidence_last() -> None:
    """The final evidence field can only describe already published record values."""
    record = stack_records.StackRecord(
        "child",
        stack_records.StackParent("parent", None),
        _SEED,
        _OTHER,
        stack_records.EVIDENCE_BIRTH,
    )
    values = stack_record_git.record_values(record)
    assert (
        tuple(stack_record_git.RecordKey)[-1] is stack_record_git.RecordKey.EVIDENCE
    ), "rollback restores evidence last"
    assert tuple(values)[-1] is stack_record_git.RecordKey.EVIDENCE, (
        "evidence publishes the complete primary record"
    )
