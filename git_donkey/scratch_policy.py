"""Classify scratch manifests and determine when their retention needs review.

This pure module supplies the rules for the scratch store and review workflow.
``validate_task`` checks a task identifier. ``validate_manifest`` checks the
decoded record against its directory and returns a typed ``Manifest``.
``decide`` reports retention status. It never authorizes removal.
"""

import dataclasses
import datetime as dt
import enum
import re
import typing as typ

type Record = dict[str, object]
DEFAULT_HOURS = 48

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


class Category(enum.StrEnum):
    """Sidecar directory names, distinct from manifest retention values."""

    ACTIVE = "active"
    EXPERIMENTS = "experiments"
    RECOVERY = "recovery"
    EVIDENCE = "evidence"
    CACHE = "cache"

    @property
    def retention(self) -> str:
        """The manifest spelling for this directory.

        Returns
        -------
        str
            Singular ``experiment`` for ``experiments``, otherwise the directory name.
        """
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


def decide(data: Manifest, now: dt.datetime) -> str:
    """Determine when an item is due for review without authorizing removal.

    Parameters
    ----------
    data : Manifest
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


@dataclasses.dataclass(frozen=True, slots=True)
class Metadata:
    """Optional edits to a task, with omitted fields preserved on update.

    Attributes
    ----------
    purpose : str, optional
        Reason for retaining the task.
    owner : str, optional
        Person or session responsible for it.
    hours : int, optional
        Lifetime from the supplied time.
    reproducible : bool, optional
        Whether the artefacts can be regenerated.
    verification : str, optional
        Method used to verify recovery material.
    capture : str, optional
        Method used to collect the data.
    source_ref : str, optional
        Source branch or ref.
    source_commit : str, optional
        Source commit identifier.
    issue : int, optional
        Associated issue number.
    pr : int, optional
        Associated pull request number.
    """

    purpose: str | None = None
    owner: str | None = None
    hours: int | None = None
    reproducible: bool | None = None
    verification: str | None = None
    capture: str | None = None
    source_ref: str | None = None
    source_commit: str | None = None
    issue: int | None = None
    pr: int | None = None

    def apply(self, data: Record, category: Category, now: dt.datetime) -> Manifest:
        """Apply explicit edits and validate the resulting record.

        Parameters
        ----------
        data : Record
            Working copy of the manifest.
        category : Category
            Intended destination.
        now : datetime.datetime
            UTC origin for the requested lifetime.

        Returns
        -------
        Manifest
            Validated version of the edited data.

        Raises
        ------
        ValueError
            If the request or task is unsafe or invalid.
        """
        data["retention"] = category.retention
        for key in ("owner", "purpose", "reproducible"):
            value = getattr(self, key)
            if value is not None:
                data[key] = value
        if self.issue is not None:
            data["related_issues"] = [self.issue]
        if self.pr is not None:
            data["related_pull_requests"] = [self.pr]
        self._lifetime(data, now)
        self._provenance(data)
        return validate_manifest(data, category)

    def _lifetime(self, data: Record, now: dt.datetime) -> None:
        """Apply the default once and reset expiry only on explicit renewal."""
        if self.hours is not None or "created_at" not in data:
            hours = DEFAULT_HOURS if self.hours is None else self.hours
            if hours < 0:
                msg = "Lifetime cannot be negative"
                raise ValueError(msg)
            data["expires_at"] = (now + dt.timedelta(hours=hours)).isoformat()
        data.setdefault("created_at", now.isoformat())

    def _provenance(self, data: Record) -> None:
        """Merge supplied verification details without losing other provenance."""
        for key in ("verification", "capture", "source_ref", "source_commit"):
            value = getattr(self, key)
            if value is not None:
                table = typ.cast("Record", data.setdefault("provenance", {}))
                table[key] = value


def check_promotion(source: Category) -> None:
    """Reject changes away from recovery retention.

    Parameters
    ----------
    source : Category
        Current category of a task changing categories.

    Raises
    ------
    ValueError
        If changing category would downgrade a recovery item.
    """
    if source is Category.RECOVERY:
        msg = "Cannot downgrade recovery retention"
        raise ValueError(msg)


def check_blockers(reasons: list[str]) -> None:
    """Evaluate the observed blockers for an intact move.

    Parameters
    ----------
    reasons : list of str
        Snapshot of the issues reported by inspection.

    Raises
    ------
    ValueError
        If any issue requires keeping the source in place.
    """
    if reasons:
        raise ValueError(reasons)
