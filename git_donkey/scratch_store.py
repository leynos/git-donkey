"""Filesystem boundary for single-task scratch transactions.

Metadata applies edits under the pure manifest policy. Task reads
the resulting TOML. Commands coordinate transactions under the lock used by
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
    import contextlib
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
    lock : callable
        Exclusive sidecar lock shared with cleanup.
    rename : callable
        Move a payload or directory on the same filesystem.
    """

    now: dt.datetime
    owner: str
    inspect: cabc.Callable[[Path], Inspection]
    lock: cabc.Callable[[Path], contextlib.AbstractContextManager[None]] = locked
    rename: cabc.Callable[[Path, Path], object] = Path.rename


def _read(path: Path, category: Category) -> Manifest:
    """Load the selected manifest without following redirections."""
    manifest = path / _MANIFEST
    _direct(manifest)
    if not manifest.is_file():
        msg = f"Missing regular manifest at {manifest}"
        raise ValueError(msg)
    data = tomllib.loads(manifest.read_text(encoding="utf-8"))
    return validate_manifest(data, category)


def _exclusive(path: Path, data: Manifest) -> None:
    """Remove only a partial manifest that this call created."""
    manifest = path / _MANIFEST
    stream = manifest.open("xb")
    try:
        with stream:
            tomli_w.dump(data, stream)
    except (OSError, ValueError):
        manifest.unlink(missing_ok=True)
        raise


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
    install : callable
        Create a new manifest exclusively and remove partial writes.
    """

    read: cabc.Callable[[Path, Category], Manifest] = _read
    replace: cabc.Callable[[Path, Manifest], None] = _replace
    install: cabc.Callable[[Path, Manifest], None] = _exclusive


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


def create(
    task: Task, metadata: Metadata, repo: Path, source: Path | None = None
) -> Manifest:
    """Create a classified task before accepting any payload.

    Parameters
    ----------
    task : Task
        Validated identifier and command dependencies.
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
        "created_at": task.runtime.now.isoformat(),
        "source_repository": str(repo),
        "owner": task.runtime.owner,
        "reproducible": False,
    }
    manifest = apply(
        metadata,
        data,
        task.category,
        expiry=metadata.deadline(task.runtime.now, creating=True),
    )
    root = validated_root(task.root)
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
    with task.runtime.lock(root):
        if source is not None:
            check_move(source, task.runtime.inspect)
        _install(task, manifest, source)
    return manifest


def update(
    task: Task,
    metadata: Metadata,
    to: Category | None,
) -> Manifest:
    """Atomically replace the manifest after any separate promotion rename.

    If interrupted between the rename and replacement, stop writers,
    verify the original category in the manifest and move the intact task
    back to its vacant original location before retrying.

    Parameters
    ----------
    task : Task
        Validated identifier and command dependencies.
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
    target = dataclasses.replace(task, category=to or task.category)
    with task.runtime.lock(task.root):
        data = apply(
            metadata,
            dict(task.read()),
            target.category,
            expiry=metadata.deadline(task.runtime.now, creating=False),
        )
        if task != target:
            check_promotion(task.category)
        check_move(task.resolve_path(), task.runtime.inspect)
        _promote(task, target, data)
        return data


def _prepare(destination: Path) -> Path:
    """Create private parents without replacing an existing task."""
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if destination.exists():
        msg = f"Task already exists at {destination}"
        raise FileExistsError(msg)
    return destination


def _install(task: Task, data: Manifest, source: Path | None) -> None:
    """Roll back an incomplete task if its initial payload cannot move."""
    path = _prepare(task.resolve_path())
    path.mkdir(mode=0o700)
    try:
        task.io.install(path, data)
    except (OSError, ValueError):
        if not any(path.iterdir()):
            path.rmdir()
        raise
    if source is not None:
        try:
            task.runtime.rename(source, path / source.name)
        except (OSError, ValueError):
            (path / _MANIFEST).unlink(missing_ok=True)
            path.rmdir()
            raise


def _promote(task: Task, target: Task, data: Manifest) -> None:
    """Restore the directory on any pre-installation failure."""
    source = task.resolve_path()
    destination = target.resolve_path()
    if task != target:
        task.runtime.rename(source, _prepare(destination))
    try:
        task.io.replace(destination, data)
    except (OSError, ValueError):
        if task != target:
            task.runtime.rename(destination, source)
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
    OSError
        If the source cannot be inspected.
    """
    _direct(source)
    hazards = inspect(source).hazards
    try:
        check_blockers(hazards)
    except MoveBlockedError as exc:
        raise ValueError(explain(source, hazards)) from exc
