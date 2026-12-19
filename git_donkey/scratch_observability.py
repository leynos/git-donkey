"""Record bounded scratch outcomes and time inspection and withdrawal.

These adapters wrap the filesystem ports wired by the scratch CLI. They log
categories and fixed outcomes without including task names or source paths.
"""

import collections.abc as cabc
import contextlib
import dataclasses
import logging
from pathlib import Path

from git_donkey import observability
from git_donkey.scratch_inspect import Inspection, inspect_source
from git_donkey.scratch_policy import Category
from git_donkey.scratch_remove import Withdrawal
from git_donkey.scratch_review import (
    ConfirmationError,
    Observation,
    Receipt,
    RecoveryAuthorizationError,
    Review,
    TaskReader,
)

_LOGGER = logging.getLogger(__name__)


@contextlib.contextmanager
def _transaction(operation: observability.Operation) -> cabc.Iterator[None]:
    """Record only a bounded outcome and operation duration."""
    recorder = observability.get_recorder()
    with recorder.span(operation):
        try:
            yield
        except (OSError, ValueError, OverflowError) as exc:
            kind: observability.ErrorKind = (
                "os_error" if isinstance(exc, OSError) else "usage_refusal"
            )
            recorder.record(
                observability.Observation(operation, "failure", error_kind=kind)
            )
            raise
        recorder.record(observability.Observation(operation, "success"))


def _event(category: Category, result: str) -> None:
    """Report the decision without exposing identifiers or credentials."""
    _LOGGER.info(
        "Scratch review",
        extra={
            "operation": "scratch_review",
            "category": category.value,
            "result": result,
        },
    )


def _withdraw_event(result: str) -> None:
    """Report a bounded removal outcome without logging filenames."""
    _LOGGER.info(
        "Scratch withdrawal", extra={"operation": "scratch_withdraw", "result": result}
    )


def _withdraw(
    path: Path, reviewed: Inspection, inspect: cabc.Callable[[Path], Inspection]
) -> None:
    """Time the filesystem command at the composition boundary."""
    with observability.get_recorder().span("scratch_withdraw"):
        Withdrawal(_withdraw_event).withdraw(path, reviewed, inspect)


def _inspect(
    path: Path, *, procfs: Path, uid: int, reviewed_pids: tuple[int, ...]
) -> Inspection:
    """Record inspection duration independently of the read adapter."""
    with observability.get_recorder().span("scratch_inspect"):
        return inspect_source(path, procfs=procfs, uid=uid, reviewed_pids=reviewed_pids)


@dataclasses.dataclass(frozen=True, slots=True)
class _ObservedRemoval[Location, T: Observation]:
    """Record review outcomes without giving authorization access to logging."""

    service: Review[Location, T]
    event: cabc.Callable[[Category, str], None]

    def remove(
        self, task: TaskReader[Location], confirm: str, *, authorize_recovery: bool
    ) -> Receipt:
        """Report typed refusals and observe the authorized withdrawal."""

        def authorized(
            location: Location, observation: T, inspect: cabc.Callable[[Location], T]
        ) -> None:
            """Record eligibility even when the subsequent withdrawal fails."""
            self.event(task.category, "eligible")
            self.service.withdraw(location, observation, inspect)

        service = dataclasses.replace(self.service, withdraw=authorized)
        try:
            receipt = Review.remove(
                service, task, confirm, authorize_recovery=authorize_recovery
            )
        except ConfirmationError as exc:
            self.event(task.category, "blocked" if exc.blockers else "eligible")
            self.event(task.category, "token_mismatch")
            raise
        except RecoveryAuthorizationError:
            self.event(task.category, "eligible")
            self.event(task.category, "recovery_refused")
            raise
        self.event(task.category, "removed")
        return receipt
