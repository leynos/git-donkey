"""Expose read-only task handles to inventory and review.

Task binds an identifier to the runtime verifier and manifest reader.
Scratch transactions use the same handle when writing a reviewed item.
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git_donkey.scratch_manifest import Manifest, retention
from git_donkey.scratch_persistence import ManifestIO
from git_donkey.scratch_policy import (
    Category,
    Retention,
    TaskId,
    validate_task,
)

if typ.TYPE_CHECKING:
    from pathlib import Path

    from git_donkey.scratch_runtime import Runtime


@dataclasses.dataclass(frozen=True, slots=True)
class Task:
    """A single named item in a sidecar, with no glob expansion.

    Attributes
    ----------
    root : Path
        Sidecar directory.
    category : Category
        Current retention directory.
    name : str
        Single task identifier.
    runtime : Runtime
        Time, default owner and inspection port supplied by the caller.
    io : ManifestIO
        Manifest persistence operations.
    """

    root: Path
    category: Category
    name: str
    runtime: Runtime
    io: ManifestIO = dataclasses.field(default_factory=ManifestIO)

    def __post_init__(self) -> None:
        """Reject invalid components before exposing a logical identifier."""
        validate_task(self.name)

    @property
    def identifier(self) -> TaskId:
        """Identify the task within this sidecar.

        Returns
        -------
        TaskId
            Category and task name separated by a slash.
        """
        return TaskId(f"{self.category.value}/{self.name}")

    def verify_path(self) -> Path:
        """Check the task identifier and every path component.

        Returns
        -------
        Path
            Absolute path to this task.

        Raises
        ------
        OSError
            If the path cannot be inspected.
        ValueError
            If the identifier is invalid or the path is redirected.
        """
        return self.runtime.verify(self.root / self.identifier)

    def read(self, directory: int | None = None) -> Manifest:
        """Load a classified item.

        Parameters
        ----------
        directory : int, optional
            Descriptor of the task directory, when the caller already holds it.

        Returns
        -------
        Manifest
            Validated version-one manifest.

        Raises
        ------
        ValueError
            If the request or task is unsafe or invalid.
        OSError
            If the manifest cannot be read.
        """
        return self.io.read(self.verify_path(), self.category, directory)

    def retention(self) -> Retention:
        """Read the typed review facts for this item.

        Returns
        -------
        Retention
            Validated owner, deadline and category policy inputs.

        Raises
        ------
        OSError
            If the manifest cannot be read.
        ValueError
            If the location or retention data is invalid.
        """
        return retention(self.read(), self.category)
