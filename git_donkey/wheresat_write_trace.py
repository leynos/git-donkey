"""One bounded observation for a write a ``git wheresat`` run performs.

The writes modules share this small recorder helper so a record refresh and a
parent-head fetch label their operations through one surface, without each
reaching into the observability module's shape itself.
"""

from __future__ import annotations

from git_donkey import observability


def observe(
    operation: observability.Operation,
    outcome: observability.Outcome,
    error_kind: observability.ErrorKind | None = None,
) -> None:
    """Record one bounded observation about one write operation."""
    observability.get_recorder().record(
        observability.Observation(
            operation=operation,
            outcome=outcome,
            error_kind=error_kind,
        )
    )
