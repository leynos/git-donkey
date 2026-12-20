"""Bind refresh observations to independently stored record identity fields.

Exercise released legacy kinds, versioned tuples and malformed metadata through
``stack_record_evidence`` and the Git adapter. Identity changes must invalidate
previous intervals before domain reconciliation or Gate 8 can use them.
"""

from __future__ import annotations

import datetime as dt
import json

import pytest

from git_donkey import stack_record_git, stack_records
from git_donkey.stack_record_evidence import (
    REFRESH_IN_PROGRESS,
    encode_refresh_evidence,
)

_SEED = "0" * 40
_OTHER = "1" * 40
_PARENT = stack_records.StackParent("parent", None)
_PARENT_TEXT = stack_record_git.render_parent(_PARENT)


def _fields(*, evidence: str) -> stack_records.RecordFields:
    """Translate a complete stored record with the supplied evidence field."""
    return stack_record_git.record_fields({
        "stackParent": _PARENT_TEXT,
        "stackBase": _SEED,
        "stackBaseRecordedFrom": _OTHER,
        "stackBaseEvidence": evidence,
    })


def _wire(target: str, started: str | None, finished: str | None) -> str:
    """Build deliberately malformed metadata with otherwise matching identity."""
    return "stack-record-refreshed@v1:" + json.dumps([
        _SEED,
        _OTHER,
        _PARENT_TEXT,
        target,
        started,
        finished,
    ])


@pytest.mark.parametrize(
    "kind",
    [stack_records.EVIDENCE_BIRTH, stack_records.EVIDENCE_REFRESHED, "legacy-evidence"],
)
def test_released_bare_kinds_keep_their_legacy_meaning(kind: str) -> None:
    """Released records remain readable without target or interval metadata."""
    result = stack_records.reconcile(
        "child", _fields(evidence=kind), _SEED, branch_exists=True
    )
    assert isinstance(result, stack_records.StackRecord), result
    assert result.evidence == kind, result
    assert result.recorded_target is None, "legacy kinds supply no target"
    assert result.recorded_at is None, "legacy kinds supply no observation"


def test_bound_interval_round_trips_the_complete_record() -> None:
    """The reversible tuple retains both observations and the complete identity."""
    start = dt.datetime(2026, 9, 1, 9, 30, tzinfo=dt.UTC)
    record = stack_records.StackRecord(
        "child",
        _PARENT,
        _SEED,
        _OTHER,
        stack_records.EVIDENCE_REFRESHED,
        recorded_target=_OTHER,
        recorded_at=start,
        recorded_until=start + dt.timedelta(seconds=1),
    )
    wire = encode_refresh_evidence(record, _PARENT_TEXT)
    result = stack_records.reconcile(
        "child", _fields(evidence=wire), _SEED, branch_exists=True
    )
    assert result == record, "binding and interval survive adapter translation"


@pytest.mark.parametrize(
    "observed", ["", "broken", "2026-09-01T10:00:00", "2026-09-01T10:00:00+01:00"]
)
def test_refresh_time_requires_aware_utc(observed: str) -> None:
    """Malformed and local clock values never become chronological evidence."""
    result = stack_records.reconcile(
        "child",
        _fields(evidence=_wire(_OTHER, observed, None)),
        _SEED,
        branch_exists=True,
    )
    assert isinstance(result, stack_records.RecordMalformed), result


@pytest.mark.parametrize("completion", ["broken", "2026-09-01T09:29:00Z"])
def test_invalid_completion_bound_is_malformed(completion: str) -> None:
    """An invalid or reversed interval remains unusable."""
    wire = _wire(_OTHER, "2026-09-01T09:30:00Z", completion)
    result = stack_records.reconcile(
        "child", _fields(evidence=wire), _SEED, branch_exists=True
    )
    assert isinstance(result, stack_records.RecordMalformed), result


@pytest.mark.parametrize(
    "wire",
    [
        "stack-record-refreshed@abcd",
        "stack-record-refreshed@v1:[]",
        "stack-record-refreshed@v1:[",
        "stack-record-refreshed@v2:[]",
        "stack-record-refreshed@v1:[1,2,3,4,5,6]",
    ],
)
def test_unreleased_or_malformed_extended_formats_are_rejected(wire: str) -> None:
    """Only one versioned extended spelling is supported for this release."""
    result = stack_records.reconcile(
        "child", _fields(evidence=wire), _SEED, branch_exists=True
    )
    assert isinstance(result, stack_records.RecordMalformed), result


def test_abbreviated_bound_target_is_malformed() -> None:
    """A captured target must remain independent of current repository abbreviations."""
    result = stack_records.reconcile(
        "child", _fields(evidence=_wire("abcd", None, None)), _SEED, branch_exists=True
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
    """The final evidence field can only describe already published values."""
    record = stack_records.StackRecord(
        "child", _PARENT, _SEED, _OTHER, stack_records.EVIDENCE_BIRTH
    )
    values = stack_record_git.record_values(record)
    assert (
        tuple(stack_record_git.RecordKey)[-1] is stack_record_git.RecordKey.EVIDENCE
    ), "rollback restores evidence last"
    assert tuple(values)[-1] is stack_record_git.RecordKey.EVIDENCE, (
        "evidence publishes the complete record"
    )
