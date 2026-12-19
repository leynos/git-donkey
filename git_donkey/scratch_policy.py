"""Classify scratch manifests and determine when their retention needs review."""

import datetime as dt
import enum
import re

_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|\+00:00)"
)


class ManifestError(ValueError):
    """An invalid manifest value prevents classification of the task."""


class Category(enum.StrEnum):
    """Sidecar directory names, distinct from manifest retention values."""

    ACTIVE = "active"
    EXPERIMENTS = "experiments"
    RECOVERY = "recovery"
    EVIDENCE = "evidence"
    CACHE = "cache"

    @property
    def retention(self) -> str:
        """The manifest spelling for this directory."""
        return "experiment" if self is Category.EXPERIMENTS else self.value


def validate_task(task: str) -> None:
    """Check that a task identifier names one visible directory.

    Parameters
    ----------
    task : str
        Stable identifier such as ``issue-456-parser-probe``.

    Raises
    ------
    ValueError
        If the identifier contains separators, hidden prefixes or unsafe text.
    """
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", task):
        msg = "Invalid task name. Expected [a-zA-Z0-9][a-zA-Z0-9._-]*"
        raise ValueError(msg)


def _require_text(value: object, key: str) -> None:
    """Reject missing and whitespace-only metadata."""
    if not isinstance(value, str) or not value.strip():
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
    if category is Category.CACHE:
        _require(
            "Cache data must be reproducible", condition=data["reproducible"] is True
        )
    provenance = data.get("provenance", {})
    if not isinstance(provenance, dict):
        msg = "provenance must be a table"
        raise ManifestError(msg)
    if category is Category.RECOVERY:
        _require_text(provenance.get("verification"), "provenance.verification")


def validate_manifest(data: dict[str, object], category: Category) -> None:
    """Check a version 1 scratch record against its containing directory.

    Parameters
    ----------
    data : dict[str, object]
        Decoded task manifest.
    category : Category
        Directory in which the task resides.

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


def decide(data: dict[str, object], now: dt.datetime) -> str:
    """Determine when an item is due for review without authorizing removal.

    Parameters
    ----------
    data : dict[str, object]
        Validated task manifest.
    now : datetime.datetime
        Timezone-aware observation time.

    Returns
    -------
    str
        Retention reason or ``expired`` once review is due.
    """
    if data["retention"] == "active":
        return "active"
    if data["retention"] == "cache" and data.get("reproducible") is not True:
        return "not-reproducible"
    if "expires_at" not in data:
        return "no-expiry"
    expiry = _timestamp(data["expires_at"], "expires_at")
    return "expired" if expiry <= now else "unexpired"
