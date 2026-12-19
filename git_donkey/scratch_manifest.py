"""Translate version-one TOML records to and from typed retention values.

Validation preserves unknown fields. Edits operate on a private copy so
failed validation never partially alters the source record.
"""

import datetime as dt
import re
import typing as typ

from git_donkey.scratch_policy import (
    Category,
    Metadata,
    Retention,
    UnverifiedRecoveryError,
    check_retention,
)

type Record = dict[str, object]
_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|\+00:00)"
)


class Manifest(typ.TypedDict):
    """Version 1 scratch record returned by ``validate_manifest``.

    Attributes
    ----------
    schema_version : int
        Format version, currently 1.
    owner : str
        Person or session responsible for the task.
    purpose : str
        Reason for keeping the data.
    source_repository : str
        Repository from which the task originated.
    created_at : str
        RFC 3339 creation time in UTC.
    retention : str
        Retention class corresponding to the category directory.
    reproducible : bool
        Whether the task data can be regenerated.
    expires_at : str, optional
        RFC 3339 review deadline in UTC.
    related_issues : list[int], optional
        Linked issue numbers.
    related_pull_requests : list[int], optional
        Linked pull request numbers.
    provenance : dict[str, object], optional
        Capture details, including mandatory verification for recovery data.
    """

    schema_version: typ.Literal[1]
    owner: str
    purpose: str
    source_repository: str
    created_at: str
    retention: str
    reproducible: bool
    expires_at: typ.NotRequired[str]
    related_issues: typ.NotRequired[list[int]]
    related_pull_requests: typ.NotRequired[list[int]]
    provenance: typ.NotRequired[dict[str, object]]


class ManifestError(ValueError):
    """An invalid manifest value prevents classification of the task."""


def _has_text(value: object) -> bool:
    """Apply the same whitespace rule to required fields and verification."""
    return isinstance(value, str) and bool(value.strip())


def _require_text(value: object, key: str) -> None:
    """Reject missing and whitespace-only metadata."""
    if not _has_text(value):
        msg = f"{key} must be a non-empty string"
        raise ManifestError(msg)


def _timestamp(value: object, key: str) -> dt.datetime:
    """Reject the non-RFC 3339 forms also accepted by fromisoformat."""
    msg = f"{key} must be an RFC 3339 UTC timestamp"
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
        raise ManifestError(msg)
    try:
        return dt.datetime.fromisoformat(value)
    except ValueError as exc:
        raise ManifestError(msg) from exc


def _require(message: str, *, condition: bool) -> None:
    """Preserve the field-specific rejection reason for each failed invariant."""
    if not condition:
        raise ManifestError(message)


def _positive_number(number: object) -> bool:
    """Exclude booleans even though Python treats them as integers."""
    return type(number) is int and number > 0


def _validate_references(data: dict[str, object]) -> None:
    """Require positive issue and pull request numbers where supplied."""
    for key in ("related_issues", "related_pull_requests"):
        numbers = data.get(key, [])
        msg = f"{key} must be a list of positive integers"
        if not isinstance(numbers, list):
            raise ManifestError(msg)
        _require(msg, condition=all(map(_positive_number, numbers)))


def _has_verification(data: dict[str, object]) -> bool:
    """Translate the optional provenance table into a policy input."""
    provenance = data.get("provenance", {})
    if not isinstance(provenance, dict):
        msg = "provenance must be a table"
        raise ManifestError(msg)
    return _has_text(provenance.get("verification"))


def _validate_retention(data: dict[str, object], category: Category) -> None:
    """Check directory agreement and category-specific retention safeguards."""
    _require(
        f"Expected retention {category.retention} under {category.value}",
        condition=data.get("retention") == category.retention,
    )
    _require(
        "reproducible must be a boolean",
        condition=isinstance(data.get("reproducible"), bool),
    )
    verified = _has_verification(data)
    try:
        check_retention(
            category,
            reproducible=data["reproducible"] is True,
            verified=verified,
        )
    except UnverifiedRecoveryError as exc:
        msg = "provenance.verification must be a non-empty string"
        raise ManifestError(msg) from exc
    except ValueError as exc:
        raise ManifestError(str(exc)) from exc


def validate_manifest(data: dict[str, object], category: Category) -> Manifest:
    """Check a version 1 scratch record against its containing directory.

    Parameters
    ----------
    data : dict[str, object]
        Decoded task manifest.
    category : Category
        Directory in which the task resides.

    Returns
    -------
    Manifest
        The checked record, preserving additional TOML fields.

    Raises
    ------
    ManifestError
        If a required field is missing or the metadata is inconsistent.
    """
    version = data.get("schema_version")
    if type(version) is not int or version != 1:
        msg = "Expected schema_version 1"
        raise ManifestError(msg)
    for key in ("owner", "purpose", "source_repository"):
        _require_text(data.get(key), key)
    _timestamp(data.get("created_at"), "created_at")
    if "expires_at" in data:
        _timestamp(data["expires_at"], "expires_at")
    _validate_references(data)
    _validate_retention(data, category)
    # Every declared field has now been checked, including optional fields.
    return typ.cast("Manifest", data)


def retention(data: Manifest, category: Category) -> Retention:
    """Decode a validated manifest for a retention decision.

    Parameters
    ----------
    data : Manifest
        Validated version-one record.
    category : Category
        Directory that supplied this record.

    Returns
    -------
    Retention
        Typed facts required by the review service.
    """
    expiry = (
        _timestamp(data["expires_at"], "expires_at") if "expires_at" in data else None
    )
    return Retention(category, data["owner"], expiry, data["reproducible"])


def apply(
    edit: Metadata, data: Record, category: Category, *, expiry: dt.datetime | None
) -> Manifest:
    """Apply explicit edits and validate the resulting record.

    Parameters
    ----------
    edit : Metadata
        Requested changes.
    data : Record
        Working copy of the manifest.
    category : Category
        Intended destination.
    expiry : datetime.datetime | None
        Explicit deadline, or None to leave the existing expiry unchanged.

    Returns
    -------
    Manifest
        Validated version of the edited data.

    Raises
    ------
    ValueError
        If the request or task is unsafe or invalid.
    """
    data = data.copy()
    data["retention"] = category.retention
    for key in ("owner", "purpose", "reproducible"):
        value = getattr(edit, key)
        if value is not None:
            data[key] = value
    if edit.issue is not None:
        data["related_issues"] = [edit.issue]
    if edit.pr is not None:
        data["related_pull_requests"] = [edit.pr]
    if expiry is not None:
        data["expires_at"] = expiry.isoformat()
    _provenance(edit, data)
    return validate_manifest(data, category)


def _provenance(edit: Metadata, data: Record) -> None:
    """Merge supplied verification details without losing other provenance."""
    for key in ("verification", "capture", "source_ref", "source_commit"):
        value = getattr(edit, key)
        if value is not None:
            table = typ.cast("Record", data.get("provenance", {})).copy()
            data["provenance"] = table
            table[key] = value
