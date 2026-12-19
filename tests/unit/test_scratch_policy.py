"""Exercise scratch classification without filesystem or clock access."""

import datetime as dt

import pytest

from git_donkey.scratch_policy import Category, decide, validate_manifest, validate_task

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
    validate_manifest(manifest, Category.EXPERIMENTS)
    assert decide(manifest, _NOW) == "no-expiry", "Missing expiry must retain data"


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
    assert decide(manifest, _NOW) == "not-reproducible", "Retain unique cache data"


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
    validate_manifest(manifest, category)
    assert decide(manifest, _NOW) == expected, "Review must respect retention"
