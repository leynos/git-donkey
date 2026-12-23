"""Translate stored and provider timestamp strings into UTC observations.

The GitHub and stack-record adapters share this ISO 8601 codec so domain gates
receive aware UTC datetime values. Missing, invalid, naive and non-UTC values
produce no observation. Callers decide whether absence is a malformed record
or unknown provider metadata. This module reads no clock and performs no I/O.
"""

from __future__ import annotations

import datetime as dt
import re


def parse_utc_observation(value: str | None) -> dt.datetime | None:
    """Decode an aware UTC instant for an adapter.

    Parameters
    ----------
    value : str | None
        ISO 8601 timestamp read from configuration or a provider payload.

    Returns
    -------
    datetime.datetime | None
        An aware UTC instant, or no usable observation.

    Examples
    --------
    >>> parse_utc_observation("2026-09-01T09:30:00Z").tzinfo
    datetime.timezone.utc
    >>> parse_utc_observation("2026-09-01T09:30:00") is None
    True

    """
    # CPython can normalize a nonzero fractional offset to UTC when its
    # whole seconds are zero. Check the original zone before trusting it.
    if value is None or not re.search(r"(?:Z|[+-]00(?::?00){0,2}(?:[.,]0+)?)\Z", value):
        return None
    try:
        observed = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return observed if observed.utcoffset() == dt.timedelta(0) else None
