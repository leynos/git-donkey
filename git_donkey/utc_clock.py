"""Provide the named production UTC clock for write-path composition.

The command composition root and standalone Git writer bind this adapter to
existing callable clock ports. Lower write helpers read only their supplied
clock, allowing deterministic tests without ambient wall-clock fallbacks.
"""

from __future__ import annotations

import datetime as dt


def utc_now() -> dt.datetime:
    """Return the host's current aware UTC observation.

    Returns
    -------
    datetime.datetime
        Current UTC wall-clock instant.

    Examples
    --------
    >>> utc_now().tzinfo is dt.UTC
    True

    """
    return dt.datetime.now(dt.UTC)
