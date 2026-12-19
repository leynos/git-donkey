"""Classify sidecar contents and coordinate reviewed task retirement.

``Inventory.scan`` combines store records with pure retention policy. The
``Review`` service consumes inspection results through the task runtime.
Preview is read-only. Removal rechecks consent under an exclusive lock
and delegates filesystem changes to the injected withdrawal adapter.
"""

from __future__ import annotations

import dataclasses
import hashlib
import typing as typ

from git_donkey.scratch_policy import Category, decide
from git_donkey.scratch_store import Record, Task, validated_root

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import contextlib
    from pathlib import Path

    from git_donkey.scratch_inspect import Inspection
    from git_donkey.scratch_store import Runtime


def _classify(task: Task) -> Record:
    """Expose the review fields of a validated task at the supplied instant."""
    data = task.read()
    return {
        "path": str(task.resolve_path()),
        "category": task.category.value,
        "owner": data["owner"],
        "expires_at": data.get("expires_at"),
        "reproducible": data["reproducible"],
        "recoverable": task.category is Category.RECOVERY,
        "reason": decide(data, task.runtime.now),
    }


@dataclasses.dataclass(slots=True)
class Inventory:
    """Hold classified tasks and the paths that require manual inspection.

    Attributes
    ----------
    tasks : list of dict
        Review fields for validated tasks.
    unclassified : list of str
        Absolute paths whose ownership or retention is unknown.
    """

    tasks: list[Record] = dataclasses.field(default_factory=list)
    unclassified: list[str] = dataclasses.field(default_factory=list)

    @classmethod
    def scan(cls, root: Path, runtime: Runtime) -> Inventory:
        """Inventory the direct children of each real category directory.

        Parameters
        ----------
        root : Path
            Absolute sidecar directory.
        runtime : Runtime
            Observation time and task dependencies.

        Returns
        -------
        Inventory
            Snapshot of the classified and unclassified paths.
        """
        result = cls()
        if not validated_root(root).exists():
            return result
        for path in sorted(root.iterdir()):
            if path.name == "README.md" and path.is_file(follow_symlinks=False):
                continue
            if path.name in Category and path.is_dir(follow_symlinks=False):
                result._category(path, runtime)
            else:
                result.unclassified.append(str(path))
        return result

    def _category(self, path: Path, runtime: Runtime) -> None:
        """Treat every malformed or unreadable child as unclassified."""
        for child in sorted(path.iterdir()):
            try:
                task = Task(path.parent, Category(path.name), child.name, runtime)
                self.tasks.append(_classify(task))
            except (ValueError, OSError):
                self.unclassified.append(str(child))


def _authorize(
    task: Task, report: Record, confirm: str, *, authorize_recovery: bool
) -> None:
    """Require an unchanged review and separate consent for recovery items."""
    if confirm != report["token"]:
        msg = f"Blocked or changed candidate: {report['blockers']}"
        raise ValueError(msg)
    if task.category is Category.RECOVERY and not authorize_recovery:
        msg = "Recovery removal requires --authorize-recovery"
        raise ValueError(msg)


@dataclasses.dataclass(frozen=True, slots=True)
class Review:
    """Apply retention and authorization rules using supplied filesystem ports.

    Parameters
    ----------
    inventory : callable
        Read all classified and unknown paths.
    lock : callable
        Exclude competing task commands.
    withdraw : callable
        Isolate and verify the approved item before removing it.
    """

    inventory: cabc.Callable[[Path, Runtime], Inventory]
    lock: cabc.Callable[[Path], contextlib.AbstractContextManager[None]]
    withdraw: cabc.Callable[[Path, Inspection, cabc.Callable[[Path], Inspection]], None]

    def _review(self, task: Task) -> tuple[Record, Inspection]:
        """Bind authorization to the exact path and observed contents."""
        result = _classify(task)
        inventory = self.inventory(task.root, task.runtime)
        observation = task.runtime.inspect(task.resolve_path())
        blockers = observation.blockers.copy()
        if inventory.unclassified:
            blockers.append("Unclassified paths in sidecar")
        if result["reason"] != "expired":
            blockers.append(str(result["reason"]))
        identity = f"{result['path']}:{observation.digest}"
        result.update(
            size=observation.size,
            git_state=observation.git_state,
            blockers=blockers,
            unclassified=inventory.unclassified,
            token=None if blockers else hashlib.sha256(identity.encode()).hexdigest(),
        )
        return result, observation

    def preview(self, task: Task) -> Record:
        """Assess one task without changing the sidecar.

        Parameters
        ----------
        task : Task
            Exact candidate.

        Returns
        -------
        Record
            Review fields and a token only for an eligible item.
        """
        report, _ = self._review(task)
        return report

    def remove(self, task: Task, confirm: str, *, authorize_recovery: bool) -> Record:
        """Revalidate a reviewed tree and report what remains.

        Parameters
        ----------
        task : Task
            Exact candidate.
        confirm : str
            Reviewed token.
        authorize_recovery : bool
            Explicit consent for this recovery item.

        Returns
        -------
        Record
            Removal receipt with the remaining inventory.
        """
        with self.lock(task.root):
            report, observation = self._review(task)
            _authorize(task, report, confirm, authorize_recovery=authorize_recovery)
            self.withdraw(task.resolve_path(), observation, task.runtime.inspect)
            remaining = self.inventory(task.root, task.runtime)
        return {
            "removed": report["path"],
            "bytes_removed": report["size"],
            "review": report,
            "retained": dataclasses.asdict(remaining),
        }
