"""Bind refresh observations to independently stored record identity fields.

Exercise released legacy kinds, versioned tuples and malformed metadata through
``stack_record_evidence`` and the Git adapter. Identity changes must invalidate
previous intervals before domain reconciliation or Gate 8 can use them.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import string

import pytest
from hypothesis import given
from hypothesis import strategies as st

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


_OBJECT_IDS = st.one_of(
    st.binary(min_size=20, max_size=20), st.binary(min_size=32, max_size=32)
).map(bytes.hex)
_COMPONENTS = st.tuples(
    st.sampled_from(tuple(string.ascii_lowercase)),
    st.text(alphabet='abcXYZ012_%"éλ', max_size=20),
).map("".join)
_BRANCHES = st.lists(_COMPONENTS, min_size=1, max_size=3).map("/".join)
_REPOSITORIES = st.tuples(
    st.from_regex(r"[A-Za-z][A-Za-z0-9_-]{0,15}", fullmatch=True),
    st.from_regex(r"[A-Za-z][A-Za-z0-9_.-]{0,15}", fullmatch=True),
).map("/".join)
_PARENTS = st.one_of(
    st.builds(stack_records.StackParent, branch=_BRANCHES, pull_request=st.none()),
    st.builds(
        stack_records.StackParent,
        branch=st.none(),
        pull_request=st.builds(
            stack_records.PullRequestIdentity,
            repository=_REPOSITORIES,
            number=st.integers(min_value=1, max_value=10**9),
        ),
    ),
)


@st.composite
def _refresh_records(draw: st.DrawFn) -> stack_records.StackRecord:
    """Generate valid identities and optional completion bounds at UTC precision."""
    started = draw(
        # Hypothesis requires naive bounds; the generated observations use UTC.
        st.datetimes(
            min_value=dt.datetime(2000, 1, 1, tzinfo=dt.UTC).replace(tzinfo=None),
            max_value=dt.datetime(2080, 1, 1, tzinfo=dt.UTC).replace(tzinfo=None),
            timezones=st.just(dt.UTC),
        )
    )
    elapsed = draw(
        st.one_of(
            st.none(),
            st.timedeltas(min_value=dt.timedelta(), max_value=dt.timedelta(days=60)),
        )
    )
    return stack_records.StackRecord(
        draw(_BRANCHES),
        draw(_PARENTS),
        draw(_OBJECT_IDS),
        draw(_OBJECT_IDS),
        stack_records.EVIDENCE_REFRESHED,
        recorded_target=draw(_OBJECT_IDS),
        recorded_at=started,
        recorded_until=None if elapsed is None else started + elapsed,
    )


def _decode_record(
    record: stack_records.StackRecord, wire: str
) -> stack_records.RecordResult:
    """Reconcile wire evidence against independently supplied identity fields."""
    fields = stack_record_git.record_fields({
        "stackParent": stack_record_git.render_parent(record.parent),
        "stackBase": record.base,
        "stackBaseRecordedFrom": record.recorded_from,
        "stackBaseEvidence": wire,
    })
    return stack_records.reconcile(
        record.branch, fields, record.base, branch_exists=True
    )


@given(record=_refresh_records())
def test_generated_refresh_evidence_round_trips(
    record: stack_records.StackRecord,
) -> None:
    """Every generated identity and UTC interval survives the storage boundary."""
    wire = encode_refresh_evidence(
        record, stack_record_git.render_parent(record.parent)
    )
    assert _decode_record(record, wire) == record, (
        "the bound tuple preserves all record fields"
    )


def _mismatched_record(
    record: stack_records.StackRecord, field: str
) -> stack_records.StackRecord:
    """Change exactly one identity field while keeping its replacement valid."""
    if field == "parent":
        parent = stack_records.StackParent(
            (record.parent.branch or "parent") + "/mismatch", None
        )
        return dataclasses.replace(record, parent=parent)
    value = record.base if field == "base" else record.recorded_from
    changed = ("1" if value[0] == "0" else "0") + value[1:]
    return dataclasses.replace(record, **{field: changed})


@given(
    record=_refresh_records(),
    field=st.sampled_from(["base", "recorded_from", "parent"]),
)
def test_generated_refresh_identity_mismatch_is_rejected(
    record: stack_records.StackRecord, field: str
) -> None:
    """Mutating any independently stored identity invalidates the old evidence."""
    wire = encode_refresh_evidence(
        record, stack_record_git.render_parent(record.parent)
    )
    mismatch = _mismatched_record(record, field)
    assert isinstance(_decode_record(mismatch, wire), stack_records.RecordMalformed), (
        "identity disagreement cannot lend an old interval to new fields"
    )


@given(record=_refresh_records())
def test_generated_reversed_refresh_interval_is_rejected(
    record: stack_records.StackRecord,
) -> None:
    """A completion before the generated start never supplies usable ordering."""
    assert record.recorded_at is not None, "generated refreshes have a UTC start"
    invalid = dataclasses.replace(
        record, recorded_until=record.recorded_at - dt.timedelta(microseconds=1)
    )
    wire = encode_refresh_evidence(
        invalid, stack_record_git.render_parent(record.parent)
    )
    assert isinstance(_decode_record(record, wire), stack_records.RecordMalformed), (
        "an invalid interval remains malformed after identity binding"
    )


@given(
    record=_refresh_records(),
    kind=st.sampled_from([
        stack_records.EVIDENCE_BIRTH,
        stack_records.EVIDENCE_REFRESHED,
        "legacy-evidence",
    ]),
)
def test_generated_legacy_records_keep_the_bare_kind(
    record: stack_records.StackRecord, kind: str
) -> None:
    """The extended codec cannot change the released path for a bare record."""
    legacy = dataclasses.replace(
        record,
        evidence=kind,
        recorded_target=None,
        recorded_at=None,
        recorded_until=None,
    )
    wire = encode_refresh_evidence(
        legacy, stack_record_git.render_parent(record.parent)
    )
    assert wire == kind, "released bare kinds retain their exact storage spelling"
    assert _decode_record(legacy, wire) == legacy, (
        "legacy identity round-trips without metadata"
    )
