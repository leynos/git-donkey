"""Translate identity-bound refresh evidence at the Git storage boundary.

The Git adapter uses a versioned JSON tuple to bind target and UTC interval
observations to the stored parent, boundary and recorded child tip. A reader
rejects a mixed generation even when a legacy writer does not publish the
in-progress marker. Released bare evidence kinds retain their legacy meaning.
The shared timestamp parser also serves the GitHub adapter.
"""

from __future__ import annotations

import dataclasses
import json
import typing as typ

from git_donkey import stack_records
from git_donkey.utc_observations import parse_utc_observation

if typ.TYPE_CHECKING:
    import datetime as dt

REFRESH_IN_PROGRESS: typ.Final = f"{stack_records.EVIDENCE_REFRESHED}@"
"""Reserved malformed evidence while record fields are being published."""
_BOUND_PREFIX = f"{stack_records.EVIDENCE_REFRESHED}@v1:"
_FIELD_COUNT = 6


@dataclasses.dataclass(frozen=True, slots=True)
class DecodedEvidence:
    """Evidence translated from storage, including any decoding failure.

    Parameters
    ----------
    kind : str | None
        Classified kind or original malformed value.
    target : str | None, optional
        Captured replay target.
    observed : datetime.datetime | None, optional
        Validated aware UTC start.
    error : str | None, optional
        Explicit decoding failure.
    completed : datetime.datetime | None, optional
        Validated upper bound of the primary write.

    """

    kind: str | None
    target: str | None = None
    observed: dt.datetime | None = None
    error: str | None = None
    completed: dt.datetime | None = None


def encode_refresh_evidence(record: stack_records.StackRecord, parent: str) -> str:
    """Bind refresh observations to the complete stored record identity.

    Parameters
    ----------
    record : StackRecord
        Record whose identity and optional refresh observations are encoded.
    parent : str
        Canonical stored parent spelling used by the Git adapter.

    Returns
    -------
    str
        Released bare kind or a versioned, reversible JSON tuple.

    Examples
    --------
    >>> record = stack_records.StackRecord(
    ...     "child", stack_records.StackParent("main", None),
    ...     "0" * 40, "1" * 40, stack_records.EVIDENCE_BIRTH,
    ... )
    >>> encode_refresh_evidence(record, "v1:branch:main")
    'stack-record-birth'

    """
    times = (record.recorded_at, record.recorded_until)
    if record.recorded_target is None and all(value is None for value in times):
        return record.evidence
    fields = [
        record.base,
        record.recorded_from,
        parent,
        record.recorded_target,
        *(value.isoformat() if value is not None else None for value in times),
    ]
    return f"{record.evidence}@v1:" + json.dumps(fields, separators=(",", ":"))


def decode_refresh_evidence(
    value: str | None,
    identity: tuple[str | None, str | None, str | None],
) -> DecodedEvidence:
    """Validate stored metadata against independently read identity fields.

    Parameters
    ----------
    value : str | None
        Stored evidence field.
    identity : tuple[str | None, str | None, str | None]
        Boundary, recorded child tip and stored parent from configuration.

    Returns
    -------
    DecodedEvidence
        Classified metadata or an explicit malformed-field reason.

    Examples
    --------
    >>> decode_refresh_evidence("stack-record-birth", (None, None, None)).kind
    'stack-record-birth'

    """
    if value == REFRESH_IN_PROGRESS:
        return DecodedEvidence(value, error="refresh publication is in progress")
    if not value or not value.startswith(f"{stack_records.EVIDENCE_REFRESHED}@"):
        return DecodedEvidence(value)
    fields = _bound_fields(value)
    if fields is None:
        return DecodedEvidence(value, error="invalid bound refresh evidence")
    if tuple(fields[:3]) != identity:
        return DecodedEvidence(
            value, error="refresh evidence does not match record identity"
        )
    target = fields[3]
    if target is None or not stack_records.is_object_id(target):
        return DecodedEvidence(value, error="invalid refresh target")
    evidence = DecodedEvidence(stack_records.EVIDENCE_REFRESHED, target)
    return _decode_observations(evidence, fields[4], fields[5])


def _bound_fields(value: str) -> tuple[str | None, ...] | None:
    """Read exactly one supported tuple of strings or absent metadata."""
    if not value.startswith(_BOUND_PREFIX):
        return None
    try:
        fields = json.loads(value.removeprefix(_BOUND_PREFIX))
    except (ValueError, RecursionError):
        return None
    if not isinstance(fields, list) or len(fields) != _FIELD_COUNT:
        return None
    if any(field is not None and not isinstance(field, str) for field in fields):
        return None
    return tuple(fields)


def _decode_observations(
    evidence: DecodedEvidence,
    started: str | None,
    finished: str | None,
) -> DecodedEvidence:
    """Validate an optional interval after binding it to the record identity."""
    if started is None and finished is None:
        return evidence
    observed = parse_utc_observation(started)
    if observed is None:
        return dataclasses.replace(evidence, error="invalid UTC refresh time")
    if finished is None:
        return dataclasses.replace(evidence, observed=observed)
    completed = parse_utc_observation(finished)
    if completed is None:
        return dataclasses.replace(evidence, error="invalid UTC refresh completion")
    if completed < observed:
        return dataclasses.replace(
            evidence, error="refresh completion precedes its start"
        )
    return dataclasses.replace(evidence, observed=observed, completed=completed)
