"""Filesystem boundary for single-task scratch transactions.

Metadata applies edits under the pure manifest policy. Task reads and writes
the resulting TOML, coordinating writers with the same sidecar lock used by
cleanup. The injected inspection port lets check_move reject busy sources.
"""

from __future__ import annotations

import dataclasses
import fcntl
import os
import tempfile
import tomllib
import typing as typ
from contextlib import contextmanager
from pathlib import Path

import tomli_w

from git_donkey.scratch_inspect import explain
from git_donkey.scratch_manifest import Manifest, apply, retention, validate_manifest
from git_donkey.scratch_policy import (
    Category,
    Metadata,
    MoveBlockedError,
    Retention,
    Source,
    TaskId,
    check_blockers,
    check_promotion,
    validate_source,
    validate_task,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import datetime as dt

    from git_donkey.scratch_inspect import Inspection

type Record = dict[str, object]
_MANIFEST = "scratch.toml"


def _direct(path: Path) -> None:
    """Reject redirected sidecar components, including dangling links."""
    if path.is_symlink() or path.resolve() != path:
        msg = f"Refusing redirected path {path}"
        raise ValueError(msg)


def validated_root(root: Path) -> Path:
    """Check a sidecar path before use.

    Parameters
    ----------
    root : Path
        Requested directory.

    Returns
    -------
    Path
        Absolute directory without redirection.

    Raises
    ------
    ValueError
        If a path component redirects access.
    """
    path = root.absolute()
    _direct(path)
    return path


@contextmanager
def locked(root: Path) -> cabc.Generator[None]:
    """Serialize writers across tasks, including moves between categories.

    Parameters
    ----------
    root : Path
        Existing sidecar directory shared by all writers.

    Yields
    ------
    None
        Exclusive access until the transaction exits.
    """
    fd = os.open(validated_root(root), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


@dataclasses.dataclass(frozen=True, slots=True)
class Runtime:
    """Inputs provided by the caller for one command.

    Attributes
    ----------
    now : datetime.datetime
        UTC time used for expiry and creation.
    owner : str
        Default task owner.
    inspect : callable
        Filesystem and activity probe.
    """

    now: dt.datetime
    owner: str
    inspect: cabc.Callable[[Path], Inspection]


def _read(path: Path, category: Category) -> Manifest:
    """Load the selected manifest without following redirections."""
    manifest = path / _MANIFEST
    _direct(manifest)
    if not manifest.is_file():
        msg = f"Missing regular manifest at {manifest}"
        raise ValueError(msg)
    data = tomllib.loads(manifest.read_text(encoding="utf-8"))
    return validate_manifest(data, category)


def _replace(path: Path, data: Manifest) -> None:
    """Make the atomic replacement the last fallible installation step."""
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=path, delete=False) as stream:
            pending = Path(stream.name)
            tomli_w.dump(data, stream)
        pending.replace(path / _MANIFEST)
    except (OSError, ValueError):
        if pending is not None:
            pending.unlink(missing_ok=True)
        raise


@dataclasses.dataclass(frozen=True, slots=True)
class ManifestIO:
    """Supply the manifest operations used under the sidecar lock.

    Attributes
    ----------
    read : callable
        Load and validate a task by directory and category.
    replace : callable
        Atomically install an updated manifest at a task directory.
    """

    read: cabc.Callable[[Path, Category], Manifest] = _read
    replace: cabc.Callable[[Path, Manifest], None] = _replace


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
    io: ManifestIO = ManifestIO()

    def __post_init__(self) -> None:
        """Reject invalid components before exposing a logical identifier."""
        validate_task(self.name)

    @property
    def identifier(self) -> TaskId:
        """The category-qualified task name within this sidecar."""
        return TaskId(f"{self.category.value}/{self.name}")

    def resolve_path(self) -> Path:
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
        path = validated_root(self.root) / self.category.value / self.name
        _direct(path)
        return path

    def read(self) -> Manifest:
        """Load a classified item.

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
        return self.io.read(self.resolve_path(), self.category)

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

    def _prepare(self) -> Path:
        """Create private parents without replacing an existing task."""
        destination = self.resolve_path()
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if destination.exists():
            msg = f"Task already exists at {destination}"
            raise FileExistsError(msg)
        return destination

    def create(
        self, metadata: Metadata, repo: Path, source: Path | None = None
    ) -> Manifest:
        """Create a classified task before accepting any payload.

        Parameters
        ----------
        metadata : Metadata
            Task details and lifetime.
        repo : Path
            Source checkout.
        source : Path, optional
            Migration source checked for inactivity before moving.

        Returns
        -------
        Manifest
            Created task and expiry.

        Raises
        ------
        ValueError
            If the request or task is unsafe or invalid.
        OSError
            If the filesystem operation fails.
        """
        data: Record = {
            "schema_version": 1,
            "created_at": self.runtime.now.isoformat(),
            "source_repository": str(repo),
            "owner": self.runtime.owner,
            "reproducible": False,
        }
        manifest = apply(
            metadata,
            data,
            self.category,
            expiry=metadata.deadline(self.runtime.now, creating=True),
        )
        root = validated_root(self.root)
        if source is not None:
            source = source.absolute()
            validate_source(
                Source(
                    is_manifest=source.name == _MANIFEST,
                    overlaps_sidecar=source.is_relative_to(root)
                    or root.is_relative_to(source),
                    contains_checkout=repo.absolute().is_relative_to(source),
                )
            )
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with locked(root):
            if source is not None:
                check_move(source, self.runtime.inspect)
            self._install(manifest, source)
        return manifest

    def _install(self, data: Manifest, source: Path | None) -> None:
        """Roll back an incomplete task if its initial payload cannot move."""
        path = self._prepare()
        path.mkdir(mode=0o700)
        manifest = path / _MANIFEST
        try:
            with manifest.open("xb") as stream:
                tomli_w.dump(data, stream)
            if source is not None:
                source.rename(path / source.name)
        except (OSError, ValueError):
            manifest.unlink(missing_ok=True)
            path.rmdir()
            raise

    def update(
        self,
        metadata: Metadata,
        to: Category | None,
    ) -> Manifest:
        """Atomically replace the manifest after any separate promotion rename.

        If interrupted between the rename and replacement, stop writers,
        verify the original category in the manifest and move the intact task
        back to its vacant original location before retrying.

        Parameters
        ----------
        metadata : Metadata
            Explicit field changes.
        to : Category, optional
            Destination category.

        Returns
        -------
        Manifest
            Final paths and expiry.

        Raises
        ------
        ValueError
            If the request or task is unsafe or invalid.
        OSError
            If the filesystem operation fails.
        """
        target = dataclasses.replace(self, category=to or self.category)
        with locked(self.root):
            data = apply(
                metadata,
                dict(self.read()),
                target.category,
                expiry=metadata.deadline(self.runtime.now, creating=False),
            )
            self._promote(target, data)
            return data

    def _promote(self, target: Task, data: Manifest) -> None:
        """Restore the directory on any pre-installation failure."""
        source = self.resolve_path()
        destination = target.resolve_path()
        if self != target:
            check_promotion(self.category)
        check_move(source, self.runtime.inspect)
        if self != target:
            source.rename(target._prepare())
        try:
            self.io.replace(destination, data)
        except (OSError, ValueError):
            if self != target:
                destination.rename(source)
            raise


def check_move(source: Path, inspect: cabc.Callable[[Path], Inspection]) -> None:
    """Check a best-effort activity snapshot before moving a source intact.

    Parameters
    ----------
    source : Path
        Path to move intact.
    inspect : callable
        Non-following filesystem probe.

    Raises
    ------
    ValueError
        If the request or task is unsafe or invalid.
    """
    _direct(source)
    hazards = inspect(source).hazards
    try:
        check_blockers(hazards)
    except MoveBlockedError as exc:
        raise ValueError(explain(source, hazards)) from exc
