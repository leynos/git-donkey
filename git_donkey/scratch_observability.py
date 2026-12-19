"""Record bounded scratch outcomes and time inspection and withdrawal.

These adapters wrap the filesystem ports wired by the scratch CLI. They log
categories and fixed outcomes without including task names or source paths.
"""

import collections.abc as cabc
import logging
from pathlib import Path

from git_donkey import observability
from git_donkey.scratch_inspect import Inspection, inspect_source
from git_donkey.scratch_policy import Category
from git_donkey.scratch_remove import withdraw

_LOGGER = logging.getLogger(__name__)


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
        withdraw(path, reviewed, inspect, _withdraw_event)


def _inspect(
    path: Path, *, procfs: Path, uid: int, reviewed_pids: tuple[int, ...]
) -> Inspection:
    """Record inspection duration independently of the read adapter."""
    with observability.get_recorder().span("scratch_inspect"):
        return inspect_source(path, procfs=procfs, uid=uid, reviewed_pids=reviewed_pids)
