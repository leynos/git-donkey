"""Review a scratch inventory and retire only one explicitly confirmed task."""

from __future__ import annotations

import dataclasses
import datetime as dt
import shutil
import typing as typ

from git_donkey.scratch_policy import Category, decide
from git_donkey.scratch_store import Record, Task

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from git_donkey.scratch_inspect import Inspection


def _entries(path: Path) -> list[Path]:
    """Treat an absent sidecar as empty."""
    return sorted(path.iterdir()) if path.exists() else []


def _classify(path: Path, category: Category) -> Record:
    """Expose the review fields of a validated task."""
    task = Task(path.parent.parent, category, path.name)
    data = task.read()
    return {
        "path": str(path),
        "category": category.value,
        "owner": data["owner"],
        "expires_at": data.get("expires_at"),
        "reproducible": data["reproducible"],
        "recoverable": category is Category.RECOVERY,
        "reason": decide(data, dt.datetime.now(dt.UTC)),
    }


@dataclasses.dataclass(slots=True)
class Inventory:
    """A complete classification snapshot, including unknown paths."""

    tasks: list[Record] = dataclasses.field(default_factory=list)
    unclassified: list[str] = dataclasses.field(default_factory=list)

    def scan(self, root: Path) -> None:
        """Inventory the direct children of each real category directory.

        Parameters
        ----------
        root : Path
            Absolute sidecar directory.
        """
        for path in _entries(root):
            if path.is_symlink():
                self.unclassified.append(str(path))
            elif path.name == "README.md" and path.is_file():
                continue
            elif path.name in Category and path.is_dir():
                self._category(path)
            else:
                self.unclassified.append(str(path))

    def _category(self, path: Path) -> None:
        """Treat every malformed or unreadable child as unclassified."""
        for child in _entries(path):
            try:
                self.tasks.append(_classify(child, Category(path.name)))
            except (ValueError, OSError):
                self.unclassified.append(str(child))


def _preview(task: Task, observation: Inspection) -> Record:
    """Fail closed on unknown neighbours or retention blockers."""
    inventory = Inventory()
    inventory.scan(task.root)
    result = _classify(task.path, task.category)
    blockers = observation.blockers.copy()
    if inventory.unclassified:
        blockers.append("Unclassified paths in sidecar")
    if result["reason"] != "expired":
        blockers.append(str(result["reason"]))
    result.update(
        size=observation.size,
        git_state=observation.git_state,
        blockers=blockers,
        unclassified=inventory.unclassified,
        token=None if blockers else observation.digest,
    )
    return result


def retire(
    task: Task,
    inspect: cabc.Callable[[Path], Inspection],
    confirm: str | None,
    *,
    authorize_recovery: bool,
) -> Record:
    """Revalidate a reviewed tree and report what remains.

    Parameters
    ----------
    task : Task
        Exact candidate.
    inspect : callable
        Filesystem fingerprint and activity probe.
    confirm : str, optional
        Reviewed digest, omitted for preview.
    authorize_recovery : bool
        Explicit consent for this recovery item.

    Returns
    -------
    Record
        Preview or removal receipt.

    Raises
    ------
    ValueError
        If the request or task is unsafe or invalid.
    """
    task.read()
    preview = _preview(task, inspect(task.path))
    if confirm is None:
        return preview
    _authorize(task, preview, confirm, authorize_recovery=authorize_recovery)
    shutil.rmtree(task.path)
    remaining = Inventory()
    remaining.scan(task.root)
    return {
        "removed": str(task.path),
        "bytes_removed": preview["size"],
        "review": preview,
        "retained": dataclasses.asdict(remaining),
    }


def _authorize(
    task: Task, preview: Record, confirm: str, *, authorize_recovery: bool
) -> None:
    """Require an unchanged review and separate consent for recovery items."""
    if confirm != preview["token"]:
        msg = f"Blocked or changed candidate: {preview['blockers']}"
        raise ValueError(msg)
    if task.category is Category.RECOVERY and not authorize_recovery:
        msg = "Recovery removal requires --authorize-recovery"
        raise ValueError(msg)
    if not shutil.rmtree.avoids_symlink_attacks:
        msg = "Safe directory removal unavailable"
        raise ValueError(msg)
