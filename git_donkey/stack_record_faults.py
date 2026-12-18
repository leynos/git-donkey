"""Classify stack-record operation failures into the observability vocabulary.

A caller that catches a refused record operation records a bounded failure kind,
so the mapping from the store's exception classes to that vocabulary lives in
one adapter module rather than in every caller.
"""

from __future__ import annotations

from git import GitCommandError

from git_donkey import observability, stack_record_ports


def refusal_kind(exc: BaseException) -> observability.ErrorKind | None:
    """Return the kind of failure a refused stack-record operation reports.

    Four failures can reach a caller from one operation, and an operator reads
    them differently: a conflict says the branch already had a record or the
    anchor moved under the write, a malformed record says the record could not
    be read back or the branch name would be unsafe in a ref path, a Git error
    says a command the store does not wrap failed, and any other store error
    says only that the operation did not happen. The conflict is named through
    its own class rather than the base error it derives from, because an
    existing record and an anchor write that lost the race are the same
    finding.

    Parameters
    ----------
    exc : BaseException
        The error the store raised, or that escaped it unwrapped.

    Returns
    -------
    observability.ErrorKind | None
        The kind to record, or ``None`` for a store error that says nothing
        beyond the operation having failed. The vocabulary has no kind for
        that, and one is not invented here: the step's outcome carries the
        finding.

    """
    match exc:
        case stack_record_ports.StackRecordConflictError():
            return "stack_record_conflict"
        case ValueError():
            return "stack_record_malformed"
        case GitCommandError():
            return "git_command_error"
        case _:
            return None
