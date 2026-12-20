"""Translate the stored refresh evidence field at the Git storage boundary.

The Git adapter uses this codec in both directions so the domain record model
receives a classified kind, a target object ID and a typed UTC observation.
Legacy evidence values retain their kind and have no refresh metadata. Invalid
reserved values carry an explicit error for domain reconciliation to report.
The shared timestamp parser also serves the GitHub adapter.
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git_donkey import stack_records
from git_donkey.utc_observations import parse_utc_observation

if typ.TYPE_CHECKING:
    import datetime as dt


REFRESH_IN_PROGRESS: typ.Final = f"{stack_records.EVIDENCE_REFRESHED}@"
"""Reserved malformed evidence while record fields are being published."""


@dataclasses.dataclass(frozen=True, slots=True)
class DecodedEvidence:
    """Evidence values translated from storage, including any decoding failure.

    Parameters
    ----------
    kind : str | None
        Classified evidence kind, or the original value when malformed.
    target : str | None, optional
        Captured replay target, when present and valid.
    observed : datetime.datetime | None, optional
        Validated aware UTC observation.
    error : str | None, optional
        Why a reserved evidence field could not be decoded.
    completed : datetime.datetime | None, optional
        Upper bound captured after writing the primary refresh.

    """

    kind: str | None
    target: str | None = None
    observed: dt.datetime | None = None
    error: str | None = None
    completed: dt.datetime | None = None


def encode_refresh_evidence(
    kind: str,
    target: str | None,
    recorded_at: dt.datetime | None = None,
    recorded_until: dt.datetime | None = None,
) -> str:
    """Encode a record evidence kind and optional refresh metadata.

    Parameters
    ----------
    kind : str
        Evidence kind, including unclassified legacy values.
    target : str | None
        Full target object ID captured at refresh.
    recorded_at : datetime.datetime | None, optional
        Aware UTC refresh observation.
    recorded_until : datetime.datetime | None, optional
        Upper bound captured after the primary write.

    Returns
    -------
    str
        Stored evidence value for the Git configuration adapter.

    Examples
    --------
    >>> encode_refresh_evidence("stack-record-birth", None)
    'stack-record-birth'

    """
    value = kind if target is None else f"{kind}@{target}"
    value = value if recorded_at is None else f"{value}@{recorded_at.isoformat()}"
    return value if recorded_until is None else f"{value}@{recorded_until.isoformat()}"


def decode_refresh_evidence(value: str | None) -> DecodedEvidence:
    """Translate a stored value without passing its wire grammar into the domain.

    Parameters
    ----------
    value : str | None
        Stored evidence field, or no field.

    Returns
    -------
    DecodedEvidence
        Classified values, or an explicit malformed-field reason.

    Examples
    --------
    >>> decode_refresh_evidence("stack-record-birth").kind
    'stack-record-birth'

    """
    if value == REFRESH_IN_PROGRESS:
        return DecodedEvidence(value, error="refresh publication is in progress")
    if not value or not value.startswith(f"{stack_records.EVIDENCE_REFRESHED}@"):
        return DecodedEvidence(value)
    kind, _, remainder = value.partition("@")
    target, separator, recorded_at = remainder.partition("@")
    if not stack_records.is_object_id(target):
        return DecodedEvidence(value, error="invalid refresh target")
    decoded = DecodedEvidence(kind, target)
    return _decode_observations(decoded, recorded_at) if separator else decoded


def _decode_observations(evidence: DecodedEvidence, value: str) -> DecodedEvidence:
    """Translate optional interval observations after validating the target."""
    started, separator, finished = value.partition("@")
    observed = parse_utc_observation(started)
    if observed is None:
        return dataclasses.replace(evidence, error="invalid UTC refresh time")
    if not separator:
        return dataclasses.replace(evidence, observed=observed)
    completed = parse_utc_observation(finished)
    if completed is None:
        return dataclasses.replace(evidence, error="invalid UTC refresh completion")
    if completed < observed:
        return dataclasses.replace(
            evidence, error="refresh completion precedes its start"
        )
    return dataclasses.replace(evidence, observed=observed, completed=completed)
