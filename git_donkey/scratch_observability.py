"""Record bounded scratch outcomes and time inspection and withdrawal.

These adapters wrap the filesystem ports wired by the scratch CLI. They log
categories and fixed outcomes without including task names or source paths.
"""

import collections.abc as cabc
import contextlib
import dataclasses
import logging

from git_donkey import observability
from git_donkey.scratch_policy import Category
from git_donkey.scratch_review import (
    ConfirmationError,
    Observation,
    Receipt,
    RecoveryAuthorizationError,
    Review,
    TaskReader,
)
from git_donkey.scratch_user_manager import Recognition

_LOGGER = logging.getLogger(__name__)


@contextlib.contextmanager
def _transaction(
    recorder: observability.Recorder, operation: observability.Operation
) -> cabc.Generator[None]:
    """Record only a bounded outcome and operation duration."""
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


def _review_events(
    error: ConfirmationError | RecoveryAuthorizationError,
) -> tuple[str, str]:
    """Translate a typed refusal into bounded review labels."""
    if isinstance(error, RecoveryAuthorizationError):
        return "eligible", "recovery_refused"
    return ("blocked" if error.blockers else "eligible"), "token_mismatch"


def _timed[**P, T](
    recorder: observability.Recorder,
    operation: observability.Operation,
    adapter: cabc.Callable[P, T],
) -> cabc.Callable[P, T]:
    """Measure an injected filesystem operation without constructing it."""

    def measured(*args: P.args, **kwargs: P.kwargs) -> T:
        """Forward the complete adapter signature unchanged."""
        with recorder.span(operation):
            return adapter(*args, **kwargs)

    return measured


def _acquire(
    fd: int, *, recorder: observability.Recorder, acquire: cabc.Callable[[int], None]
) -> None:
    """Measure only the wait for exclusive access."""
    with _transaction(recorder, "scratch_lock_wait"):
        acquire(fd)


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


def _user_manager_event(result: Recognition) -> None:
    """Say why the user manager's denied probes were or were not passed over."""
    _LOGGER.info(
        "Scratch user manager",
        extra={"operation": "scratch_user_manager", "result": result},
    )


def _withdraw_event(result: str) -> None:
    """Report a bounded removal outcome without logging filenames."""
    _LOGGER.info(
        "Scratch withdrawal", extra={"operation": "scratch_withdraw", "result": result}
    )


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
        except (ConfirmationError, RecoveryAuthorizationError) as exc:
            for label in _review_events(exc):
                self.event(task.category, label)
            raise
        self.event(task.category, "removed")
        return receipt
