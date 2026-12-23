"""Observe refresh admission and write outcomes using bounded labels only.

The coordinator decides which read or write to perform and formats its result
elsewhere. This adapter times the supplied write and maps typed failures and
warning states to the recorder vocabulary, preserving exceptions unchanged.
"""

from __future__ import annotations

import typing as typ

from git_donkey import observability, stack_record_faults, stack_record_ports
from git_donkey.wheresat_write_trace import observe

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_OPERATION: typ.Final[observability.Operation] = "stack_record_write"

_COMPLETED_WRITES: typ.Final[
    cabc.Mapping[
        stack_record_ports.RefreshWarning | None,
        tuple[observability.Outcome, observability.ErrorKind | None],
    ]
] = {
    None: ("success", None),
    stack_record_ports.RefreshWarning.COMPLETION_UNCONFIRMED: (
        "unavailable",
        "stack_record_completion_unavailable",
    ),
    stack_record_ports.RefreshWarning.PUBLICATION_RECOVERED: ("recovered", None),
}


def rejected(error_kind: observability.ErrorKind | None = None) -> None:
    """Observe refresh admission refusal with no private diagnostic.

    Parameters
    ----------
    error_kind : observability.ErrorKind | None, optional
        Existing bounded classification, when available.

    """
    observe(_OPERATION, "rejected", error_kind=error_kind)


def observed_write(
    write: cabc.Callable[[], stack_record_ports.RefreshWarning | None],
) -> stack_record_ports.RefreshWarning | None:
    """Observe a supplied write independently of query and message formatting.

    Parameters
    ----------
    write : collections.abc.Callable
        Refresh operation with all required dependencies already bound.

    Returns
    -------
    stack_record_ports.RefreshWarning | None
        Original typed warning or ordinary success.

    Raises
    ------
    StackRecordError
        Original write failure, after recording its bounded class.
    ValueError
        Original validation refusal, after recording its bounded class.
    KeyboardInterrupt
        Original cancellation, after recording the bounded interrupted outcome.

    """
    observe(_OPERATION, "started")
    with observability.get_recorder().span(_OPERATION):
        try:
            warning = write()
        except KeyboardInterrupt:
            observe(_OPERATION, "interrupted")
            raise
        except (stack_record_ports.StackRecordError, ValueError) as error:
            kind = (
                "stack_record_publication_unverified"
                if isinstance(
                    error, stack_record_ports.StackRecordPublicationUncertainError
                )
                else stack_record_faults.refusal_kind(error)
            )
            observe(_OPERATION, "failure", error_kind=kind)
            raise
    outcome, kind = _COMPLETED_WRITES[warning]
    observe(_OPERATION, outcome, error_kind=kind)
    return warning
