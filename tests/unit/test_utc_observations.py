"""Adapter timestamp translation for stored records and GitHub metadata.

These tests keep malformed provider and configuration timestamps out of domain
Gate 8. Both adapters share the codec in ``git_donkey.utc_observations`` so UTC
validation has one owner while each caller decides how to report invalid input.
"""

from __future__ import annotations

import datetime as dt

import pytest

from git_donkey.utc_observations import parse_utc_observation


@pytest.mark.parametrize(
    "value",
    [None, "", "broken", "2026-09-01T09:30:00", "2026-09-01T09:30:00+01:00"],
)
def test_invalid_or_non_utc_timestamp_has_no_observation(value: str | None) -> None:
    """Serialization details cannot become usable chronology by accident."""
    assert parse_utc_observation(value) is None, "unusable clocks supply no UTC instant"


@pytest.mark.parametrize("suffix", ["Z", "+00:00", "-0000", "+00:00:00.0"])
def test_aware_utc_formats_produce_one_typed_instant(suffix: str) -> None:
    """Provider and stored timestamp spellings translate to equal domain values."""
    actual = parse_utc_observation(f"2026-09-01T09:30:00.900000{suffix}")
    expected = dt.datetime(2026, 9, 1, 9, 30, microsecond=900000, tzinfo=dt.UTC)
    assert actual == expected, "the adapter retains precision before the gate rounds"


@pytest.mark.parametrize("offset", ["+00:00:00.5", "-00:00:00.5", "+000000,0000001"])
def test_fractional_nonzero_offset_is_not_utc(offset: str) -> None:
    """Reject fractions that the standard parser can silently round to UTC."""
    value = f"2026-09-01T09:30:00{offset}"
    assert parse_utc_observation(value) is None, value
