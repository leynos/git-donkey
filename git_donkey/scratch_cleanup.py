"""Dispatch a scratch cleanup request against a composed review service.

Preview is a query. Confirmed withdrawal records outcomes and carries the
review location through a refusal without another filesystem lookup.
"""

import collections.abc as cabc
import dataclasses
from pathlib import Path

from git_donkey.scratch_inspect import Inspection
from git_donkey.scratch_observability import _ObservedRemoval
from git_donkey.scratch_policy import Category
from git_donkey.scratch_review import ConfirmationError, Preview, Receipt, Review
from git_donkey.scratch_store import Task

type _Event = cabc.Callable[[Category, str], None]


@dataclasses.dataclass(frozen=True, slots=True)
class _Review:
    """Separate preview from item-specific confirmation."""

    root: Path | None = None
    reviewed_pid: tuple[int, ...] = ()
    confirm: str | None = None
    authorize_recovery: bool = False


class _ConfirmationRefusalError(ValueError):
    """Attach the pre-review location without further storage access."""

    def __init__(self, location: Path, error: ConfirmationError) -> None:
        """Keep the original refusal and the location used for review."""
        super().__init__(error)
        self.location = location
        self.error = error


def _review_task(
    service: Review[Path, Inspection], item: Task, options: _Review, event: _Event
) -> Preview | Receipt:
    """Keep the preview query separate from confirmed withdrawal."""
    if options.confirm is None:
        return service.preview(item)
    location = item.verify_path()
    try:
        observed = _ObservedRemoval(service, event)
        return observed.remove(
            item, options.confirm, authorize_recovery=options.authorize_recovery
        )
    except ConfirmationError as exc:
        raise _ConfirmationRefusalError(location, exc) from exc
