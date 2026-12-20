"""Exercise the pure scratch policy without filesystem or clock access.

A manifest fixture supplies decoded task data. Hypothesis generates task names
and pairs of UTC timestamps to check the grammar and review deadline.
"""

import dataclasses
import datetime as dt
import string

import pytest
from hypothesis import given
from hypothesis import strategies as st

from git_donkey.scratch_blockers import BlockerKind, git_blocker
from git_donkey.scratch_manifest import apply, retention, validate_manifest
from git_donkey.scratch_policy import (
    Category,
    Metadata,
    Retention,
    Source,
    decide,
    validate_source,
    validate_task,
)

_NOW = dt.datetime(2026, 9, 22, 12, tzinfo=dt.UTC)
_EXPIRED = "2026-09-22T12:00:00Z"


@pytest.fixture
def manifest() -> dict[str, object]:
    """Build a classified experiment with no scheduled expiry."""
    return {
        "schema_version": 1,
        "owner": "session-1",
        "purpose": "test the parser",
        "source_repository": "/repo",
        "created_at": "2026-09-20T12:00:00+00:00",
        "retention": "experiment",
        "reproducible": False,
    }


@pytest.mark.parametrize("task", ["", ".", "..", "../x", "/x", "a/b", r"a\b", "x\n"])
def test_invalid_task(task: str) -> None:
    """A task may only name a single visible component."""
    with pytest.raises(ValueError, match="task"):
        validate_task(task)


def test_open_ended_experiment(manifest: dict[str, object]) -> None:
    """The plural directory maps to singular retention without assuming expiry."""
    validate_task("issue-456-parser-probe")
    record = validate_manifest(manifest, Category.EXPERIMENTS)
    assert decide(retention(record, Category.EXPERIMENTS), _NOW) == "no-expiry", (
        "Missing expiry must retain data"
    )


@pytest.mark.parametrize(
    ("key", "invalid"),
    [
        ("schema_version", True),
        ("schema_version", 1.0),
        ("purpose", " "),
        ("owner", None),
        ("source_repository", 7),
        ("created_at", "2026-09-20"),
        ("expires_at", "2026-09-20T12:00:00+01:00"),
        ("expires_at", "2026-02-31T12:00:00Z"),
        ("retention", "experiments"),
        ("reproducible", 1),
        ("related_issues", [True]),
        ("related_issues", [0]),
        ("related_issues", [-1]),
        ("related_pull_requests", [0]),
        ("related_pull_requests", [-1]),
        ("related_pull_requests", "42"),
        ("provenance", "text"),
    ],
)
def test_invalid_manifest(
    manifest: dict[str, object], key: str, invalid: object
) -> None:
    """Invalid metadata blocks classification."""
    manifest[key] = invalid
    with pytest.raises(ValueError, match=key):
        validate_manifest(manifest, Category.EXPERIMENTS)


@pytest.mark.parametrize("provenance", [{}, {"verification": " "}, {"verification": 1}])
def test_unverified_recovery(
    manifest: dict[str, object], provenance: dict[str, object]
) -> None:
    """A recovery record must describe how the copy was verified."""
    manifest.update(retention="recovery", provenance=provenance)
    with pytest.raises(ValueError, match="verification"):
        validate_manifest(manifest, Category.RECOVERY)


def test_unreproducible_cache(manifest: dict[str, object]) -> None:
    """Cache records must be reproducible even after expiry."""
    manifest.update(retention="cache", expires_at=_EXPIRED)
    with pytest.raises(ValueError, match="reproducible"):
        validate_manifest(manifest, Category.CACHE)
    record = Retention(Category.CACHE, "session", _NOW, reproducible=False)
    assert decide(record, _NOW) == "not-reproducible", "Retain unique cache data"


@pytest.mark.parametrize(
    ("category", "expiry", "expected"),
    [
        (Category.ACTIVE, _EXPIRED, "active"),
        (Category.EVIDENCE, "2026-09-22T12:00:00.001Z", "unexpired"),
        (Category.CACHE, _EXPIRED, "expired"),
        (Category.RECOVERY, _EXPIRED, "expired"),
        (Category.EXPERIMENTS, _EXPIRED, "expired"),
    ],
)
def test_expiry_boundary(
    manifest: dict[str, object], category: Category, expiry: str, expected: str
) -> None:
    """Expiry allows review at the deadline unless active ownership prevails."""
    manifest.update(
        retention=category.retention,
        expires_at=expiry,
        reproducible=category is Category.CACHE,
        provenance={"verification": "bundle verified"},
        related_issues=[1, 2],
    )
    record = validate_manifest(manifest, category)
    assert decide(retention(record, category), _NOW) == expected, (
        "Review must respect retention"
    )


@given(task=st.text())
def test_task_grammar(task: str) -> None:
    """Only ASCII alphanumerics may start a task, with ._- allowed thereafter."""
    initial = string.ascii_letters + string.digits
    allowed = initial + "._-"
    valid = task.startswith(tuple(initial)) and all(c in allowed for c in task)
    if valid:
        validate_task(task)
    else:
        with pytest.raises(ValueError, match="task"):
            validate_task(task)


_UTC_TIMES = st.datetimes(timezones=st.just(dt.UTC))


@pytest.mark.parametrize("category", [c for c in Category if c is not Category.ACTIVE])
@given(now=_UTC_TIMES, expiry=_UTC_TIMES)
def test_review_deadline(
    category: Category, now: dt.datetime, expiry: dt.datetime
) -> None:
    """Reproducible material outside active is due exactly at or after expiry."""
    record = validate_manifest(
        {
            "schema_version": 1,
            "owner": "session-1",
            "purpose": "test the parser",
            "source_repository": "/repo",
            "created_at": min(now, expiry).isoformat(),
            "expires_at": expiry.isoformat(),
            "retention": category.retention,
            "reproducible": True,
            "provenance": {"verification": "bundle verified"},
        },
        category,
    )
    expected = "expired" if expiry <= now else "unexpired"
    assert decide(retention(record, category), now) == expected, (
        "Review deadline must be inclusive"
    )


def test_source_facts() -> None:
    """Each protected location independently vetoes migration."""
    clear = Source(is_manifest=False, overlaps_sidecar=False, contains_checkout=False)
    validate_source(clear)
    for field in dataclasses.fields(clear):
        with pytest.raises(ValueError, match="Cannot migrate"):
            validate_source(dataclasses.replace(clear, **{field.name: True}))


def test_apply_preserves_open_ended_retention(manifest: dict[str, object]) -> None:
    """An update without an expiry does not invent a deadline or creation time."""
    result = apply(
        Metadata(purpose="changed"), manifest, Category.EXPERIMENTS, expiry=None
    )
    assert "expires_at" not in result, "The caller decides whether to supply a deadline"
    assert result["created_at"] == manifest["created_at"], "Keep the original creation"
    del manifest["created_at"]
    with pytest.raises(ValueError, match="created_at"):
        apply(Metadata(), manifest, Category.EXPERIMENTS, expiry=None)


@given(linked=st.booleans(), registrations=st.booleans())
def test_git_dependencies(*, linked: bool, registrations: bool) -> None:
    """Standalone repositories need publication review. Both link ends block moves."""
    reason = git_blocker("clone", linked=linked, registrations=registrations)
    assert (reason.kind is BlockerKind.PUBLICATION) == (
        not linked and not registrations
    ), "Only independent repositories may move intact"


@given(
    owner=st.text(min_size=1).filter(str.strip),
    issues=st.lists(st.integers(min_value=1)),
    extra=st.text(),
)
def test_manifest_edit_round_trip(owner: str, issues: list[int], extra: str) -> None:
    """An edit keeps unowned fields and leaves the input record unchanged."""
    original: dict[str, object] = {
        "schema_version": 1,
        "owner": owner,
        "purpose": "initial",
        "source_repository": "/repo",
        "created_at": _NOW.isoformat(),
        "retention": Category.EXPERIMENTS.retention,
        "reproducible": False,
        "related_issues": issues,
        "extension": extra,
    }
    expected = {**original, "purpose": "updated"}
    validated = validate_manifest(original, Category.EXPERIMENTS)
    updated = apply(
        Metadata(purpose="updated"), dict(validated), Category.EXPERIMENTS, expiry=None
    )
    assert validate_manifest(dict(updated), Category.EXPERIMENTS) == expected, (
        "Preserve unrelated fields"
    )
    assert original["purpose"] == "initial", "Never mutate the submitted record"
