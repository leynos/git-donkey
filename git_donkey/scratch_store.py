"""Filesystem boundary for single-task scratch transactions.

Metadata applies edits under the pure manifest policy. Task reads
the resulting TOML. Commands coordinate transactions under the lock used by
cleanup. The injected inspection port lets check_move reject busy sources.
"""

from __future__ import annotations

import contextlib
import dataclasses
import fcntl
import os
import typing as typ
from contextlib import contextmanager
from pathlib import Path

from git_donkey.scratch_blockers import Blocker, MoveBlockedError, check_blockers
from git_donkey.scratch_manifest import Manifest, apply, retention
from git_donkey.scratch_persistence import _MANIFEST, ManifestIO, _direct
from git_donkey.scratch_policy import (
    Category,
    Metadata,
    Retention,
    Source,
    TaskId,
    check_promotion,
    validate_source,
    validate_task,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import datetime as dt

    from git_donkey.scratch_inspect import Inspection

type Record = dict[str, object]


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
    # Check before collapsing parents so that alias/.. cannot hide a link.
    for component in (*reversed(path.parents), path):
        if component.is_symlink():
            msg = f"Refusing redirected path {path}"
            raise ValueError(msg)
    normalized = Path(os.path.normpath(path))
    _direct(normalized)
    return normalized


def _exclusive(fd: int) -> None:
    """Acquire the writer lock without telemetry."""
    fcntl.flock(fd, fcntl.LOCK_EX)


@contextmanager
def locked(
    root: Path, *, acquire: cabc.Callable[[int], None] = _exclusive
) -> cabc.Generator[int]:
    """Serialize writers across tasks, including moves between categories.

    Parameters
    ----------
    root : Path
        Existing sidecar directory shared by all writers.

    acquire : callable, optional
        Acquire the exclusive lock, optionally recording the wait.

    Yields
    ------
    int
        Locked directory descriptor valid until the transaction exits.
    """
    fd = os.open(validated_root(root), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        acquire(fd)
        yield fd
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
    lock: cabc.Callable[[Path], contextlib.AbstractContextManager[int]] = locked
    rename: cabc.Callable[[Path, Path], object] = Path.rename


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
        return self.io.read(self.verify_path(), self.category)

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
                contains_checkout=repo.resolve().is_relative_to(source),
            )
        )
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with task.runtime.lock(root) as root_fd:
        if source is not None:
            check_move(source, task.runtime.inspect)
        _install(task, manifest, source, root_fd)
    return manifest


def _plan_update(
    current: Manifest,
    metadata: Metadata,
    categories: tuple[Category, Category],
    now: dt.datetime,
) -> tuple[Manifest, bool]:
    """Validate the edits and decide whether the transaction requires a move."""
    source, target = categories
    data = apply(
        metadata, dict(current), target, expiry=metadata.deadline(now, creating=False)
    )
    if source != target:
        check_promotion(source)
    return data, source != target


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
    with (
        task.runtime.lock(task.root) as root_fd,
        _directory(root_fd, task.category.value) as parent,
        _directory(parent, task.name) as item,
    ):
        _verify_item(task.verify_path(), item)
        data, moving = _plan_update(
            task.read(), metadata, (task.category, target.category), task.runtime.now
        )
        check_move(task.verify_path(), task.runtime.inspect)
        _verify_item(task.verify_path(), item)
        path = _descriptor_path(item)
        if not moving:
            task.io.replace(path, data)
        else:
            target.verify_path()
            _prepare(root_fd, target.category)
            with _directory(root_fd, target.category.value) as destination:
                source = _descriptor_path(parent) / task.name
                moved = _descriptor_path(destination) / task.name
                with _promotion(task.runtime, item, source, moved):
                    task.io.replace(path, data)
        return data


def _descriptor_path(fd: int) -> Path:
    """Keep Path-based operations bound to the open Linux directory."""
    return Path(f"/proc/self/fd/{fd}")


def _prepare(root_fd: int, category: Category) -> None:
    """Create the category beneath the locked root before opening it no-follow."""
    with contextlib.suppress(FileExistsError):
        os.mkdir(category.value, mode=0o700, dir_fd=root_fd)


@contextmanager
def _directory(parent_fd: int, name: str) -> cabc.Iterator[int]:
    """Hold the selected directory independently of later path substitutions."""
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    try:
        yield fd
    finally:
        os.close(fd)


def _install(task: Task, data: Manifest, source: Path | None, root_fd: int) -> None:
    """Keep creation and rollback relative to the locked directory."""
    task.verify_path()
    _prepare(root_fd, task.category)
    with _directory(root_fd, task.category.value) as parent:
        os.mkdir(task.name, mode=0o700, dir_fd=parent)
        with _directory(parent, task.name) as fd:
            try:
                _populate(task, _descriptor_path(fd), data, source)
            except (OSError, ValueError):
                _discard_empty(parent, task.name, fd)
                raise


def _discard_empty(parent: int, name: str, fd: int) -> None:
    """Leave replacements and competing manifests intact on failure."""
    with contextlib.suppress(FileNotFoundError):
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if os.path.samestat(info, os.fstat(fd)) and not os.listdir(fd):
            os.rmdir(name, dir_fd=parent)


def _populate(task: Task, path: Path, data: Manifest, source: Path | None) -> None:
    """Roll back the new manifest when migrating an initial payload fails."""
    task.io.install(path, data)
    if source is not None:
        try:
            task.runtime.rename(source, path / source.name)
        except (OSError, ValueError):
            (path / _MANIFEST).unlink(missing_ok=True)
            raise


def _verify_item(entry: Path, item: int) -> None:
    """Compare the entry itself, including when a link points back to the task."""
    if not os.path.samestat(entry.lstat(), os.fstat(item)):
        msg = "Task changed during update"
        raise ValueError(msg)


def _move_item(runtime: Runtime, item: int, source: Path, target: Path) -> None:
    """Undo a last-moment substitution before any manifest can be committed."""
    _verify_item(source, item)
    if os.path.lexists(target):
        msg = f"Task already exists at {target.resolve()}"
        raise FileExistsError(msg)
    runtime.rename(source, target)
    try:
        _verify_item(target, item)
    except ValueError:
        if not os.path.lexists(source):
            runtime.rename(target, source)
        raise


@contextmanager
def _promotion(
    runtime: Runtime, item: int, source: Path, moved: Path
) -> cabc.Iterator[None]:
    """Apply the same identity checks to promotion and rollback."""
    _move_item(runtime, item, source, moved)
    try:
        yield
    except (OSError, ValueError):
        _move_item(runtime, item, moved, source)
        raise


class MoveRefusedError(ValueError):
    """Attach the inspected source to a typed policy refusal.

    Attributes
    ----------
    source : Path
        Location that cannot be moved or updated.
    reasons : list of Blocker
        Dependencies and inspection gaps observed at that location.
    """

    def __init__(self, source: Path, reasons: list[Blocker]) -> None:
        """Preserve the observations for rendering by the caller."""
        super().__init__("Move refused")
        self.source = source
        self.reasons = reasons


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
    MoveRefusedError
        If the inspection identifies an active dependency.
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
        raise MoveRefusedError(source, hazards) from exc
