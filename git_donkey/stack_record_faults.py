"""Classify, serialize, and report failures for stack-record operations.

A caller that catches a refused record operation records a bounded failure kind,
so the mapping from the store's exception classes to that vocabulary lives in
one adapter module rather than in every caller. The record lock wrapper and the
Git-failure line extractor live here too, so the read and write halves and the
sweep share one implementation without importing one another. Restoration
outcomes and probe timing are observed here separately from recovery policy;
only bounded states reach the recorder, while primary exceptions retain their
identity and incomplete repair receives static operator guidance.
"""

from __future__ import annotations

import contextlib
import typing as typ

from git import GitCommandError

from git_donkey import observability, stack_record_lock, stack_record_ports

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git import Repo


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
    finding. An incomplete rollback is reported ahead of the primary failure's
    broader class, without losing the primary exception or diagnostic.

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
        case stack_record_ports.StackRecordError(restoration_complete=False):
            return "stack_record_rollback_incomplete"
        case stack_record_ports.StackRecordConflictError():
            return "stack_record_conflict"
        case ValueError():
            return "stack_record_malformed"
        case GitCommandError():
            return "git_command_error"
        case _:
            return None


@contextlib.contextmanager
def mutation_lock(repo: Repo) -> cabc.Generator[None]:
    """Hold ``repo``'s record lock, translating its failure.

    Parameters
    ----------
    repo : Repo
        Repository whose git directory holds the lock file.

    Yields
    ------
    None
        The lock is held for the duration of the block.

    Raises
    ------
    stack_record_ports.StackRecordError
        If the lock cannot be opened.

    """
    try:
        with stack_record_lock.record_lock(repo):
            yield
    except stack_record_lock.RecordLockError as exc:
        raise stack_record_ports.StackRecordError(str(exc)) from exc


def git_failure(exc: GitCommandError) -> str:
    """Return the most specific line Git reported for ``exc``.

    Parameters
    ----------
    exc : GitCommandError
        Failure reported by GitPython.

    Returns
    -------
    str
        The first stderr line, or a status fallback when stderr is empty.

    """
    lines = (exc.stderr or "").strip().splitlines()
    if lines:
        return lines[0]
    return f"git exited with status {exc.status}"


def report_restoration(
    failure: stack_record_ports.StackRecordError | KeyboardInterrupt,
    *,
    complete: bool,
) -> None:
    """Expose a repair result while retaining the original failure object.

    Parameters
    ----------
    failure : StackRecordError | KeyboardInterrupt
        Original write failure or cancellation to retain.
    complete : bool
        Whether every restoration step completed successfully.

    """
    if isinstance(failure, stack_record_ports.StackRecordError):
        failure.restoration_complete = complete
    if not complete:
        failure.add_note(stack_record_ports.INCOMPLETE_ROLLBACK_NOTE)
    observability.get_recorder().record(
        observability.Observation(
            operation="stack_record_restore",
            outcome="success" if complete else "failure",
            error_kind=None if complete else "stack_record_rollback_incomplete",
        )
    )


def observe_publication_probe(probe: cabc.Callable[[], bool | None]) -> bool | None:
    """Time and label a recovery query without deciding its restoration policy.

    Parameters
    ----------
    probe : collections.abc.Callable
        Read-only probe returning committed, incomplete or unknown state.

    Returns
    -------
    bool | None
        The probe's result, unchanged.

    Raises
    ------
    KeyboardInterrupt
        If the probe is interrupted, after observing an unknown result.

    """
    try:
        with observability.get_recorder().span("stack_record_recovery"):
            state = probe()
    except KeyboardInterrupt:
        _observe_recovery(state=None)
        raise
    _observe_recovery(state=state)
    return state


def _observe_recovery(*, state: bool | None) -> None:
    """Report only the bounded acknowledgement state."""
    outcomes: dict[bool | None, observability.Outcome] = {
        True: "success",
        False: "rejected",
        None: "unverified",
    }
    observability.get_recorder().record(
        observability.Observation(
            operation="stack_record_recovery",
            outcome=outcomes[state],
            error_kind="stack_record_publication_unverified" if state is None else None,
        )
    )
