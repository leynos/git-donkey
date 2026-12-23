"""Verify the UTC observation contract of the production wall-clock adapter.

Command composition and the standalone writer bind this callable to explicit
clock ports. Its observations must be aware UTC values before storage parsing
or interval comparisons use them.
"""

from __future__ import annotations

import datetime as dt

from git_donkey.utc_clock import utc_now


def test_production_clock_returns_an_aware_utc_observation() -> None:
    """The concrete host clock implements the write ports' UTC precondition."""
    assert utc_now().tzinfo is dt.UTC, (
        "production observations carry an explicit UTC timezone"
    )
