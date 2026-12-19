"""Filesystem boundary for single-task scratch transactions.

Metadata applies edits under the pure manifest policy. Task reads and writes
the resulting TOML, coordinating writers with the same sidecar lock used by
cleanup. The injected inspection port lets check_move reject busy sources.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import fcntl
import os
import tempfile
import tomllib
import typing as typ
from contextlib import contextmanager
from pathlib import Path

import tomli_w

from git_donkey.scratch_policy import (
    DEFAULT_HOURS,
    Category,
    Manifest,
    validate_manifest,
    validate_task,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey.scratch_inspect import Inspection

type Record = dict[str, object]
_MANIFEST = "scratch.toml"


@dataclasses.dataclass(frozen=True, slots=True)
class Metadata:
    """Optional edits to a task, with omitted fields preserved on update.

    Attributes
    ----------
    purpose : str, optional
        Reason for retaining the task.
    owner : str, optional
        Person or session responsible for it.
    hours : int, optional
        Lifetime from the supplied time.
    reproducible : bool, optional
        Whether the artefacts can be regenerated.
    verification : str, optional
        Method used to verify recovery material.
    capture : str, optional
        Method used to collect the data.
    source_ref : str, optional
        Source branch or ref.
    source_commit : str, optional
        Source commit identifier.
    issue : int, optional
        Associated issue number.
    pr : int, optional
        Associated pull request number.
    """

    purpose: str | None = None
    owner: str | None = None
    hours: int | None = None
    reproducible: bool | None = None
    verification: str | None = None
    capture: str | None = None
    source_ref: str | None = None
    source_commit: str | None = None
    issue: int | None = None
    pr: int | None = None

    def apply(self, data: Record, category: Category, now: dt.datetime) -> Manifest:
        """Apply explicit edits and validate the resulting record.

        Parameters
        ----------
        data : Record
            Working copy of the manifest.
        category : Category
            Intended destination.
        now : datetime.datetime
            UTC origin for the requested lifetime.

        Returns
        -------
        Manifest
            Validated version of the edited data.

        Raises
        ------
        ValueError
            If the request or task is unsafe or invalid.
        """
        data["retention"] = category.retention
        for key in ("owner", "purpose", "reproducible"):
            value = getattr(self, key)
            if value is not None:
                data[key] = value
        if self.issue is not None:
            data["related_issues"] = [self.issue]
        if self.pr is not None:
            data["related_pull_requests"] = [self.pr]
        self._lifetime(data, now)
        self._provenance(data)
        return validate_manifest(data, category)

    def _lifetime(self, data: Record, now: dt.datetime) -> None:
        """Apply the default once and reset expiry only on explicit renewal."""
        if self.hours is not None or "created_at" not in data:
            hours = DEFAULT_HOURS if self.hours is None else self.hours
            if hours < 0:
                msg = "Lifetime cannot be negative"
                raise ValueError(msg)
            data["expires_at"] = (now + dt.timedelta(hours=hours)).isoformat()
        data.setdefault("created_at", now.isoformat())

    def _provenance(self, data: Record) -> None:
        """Merge supplied verification details without losing other provenance."""
        for key in ("verification", "capture", "source_ref", "source_commit"):
            value = getattr(self, key)
            if value is not None:
                table = typ.cast("Record", data.setdefault("provenance", {}))
                table[key] = value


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


def _validate_source(source: Path, root: Path, repo: Path) -> None:
    """Keep manifests, sidecars and the source checkout in place."""
    if source.name == _MANIFEST:
        msg = "Cannot migrate an existing manifest"
        raise ValueError(msg)
    if source.is_relative_to(root) or root.is_relative_to(source):
        msg = "Cannot migrate from or around the sidecar"
        raise ValueError(msg)
    if repo.is_relative_to(source):
        msg = "Cannot migrate the checkout or a parent"
        raise ValueError(msg)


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
    """

    root: Path
    category: Category
    name: str
    runtime: Runtime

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
        validate_task(self.name)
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
        """
        manifest = self.resolve_path() / _MANIFEST
        _direct(manifest)
        if not manifest.is_file():
            msg = f"Missing regular manifest at {manifest}"
            raise ValueError(msg)
        data = tomllib.loads(manifest.read_text(encoding="utf-8"))
        return validate_manifest(data, self.category)

    def _report(self, data: Manifest) -> Record:
        """Return paths and retention details without exposing arbitrary metadata."""
        return {
            "sidecar": str(self.root),
            "category": self.category.value,
            "path": str(self.resolve_path()),
            "manifest": str(self.resolve_path() / _MANIFEST),
            "retention": data["retention"],
            "expires_at": data.get("expires_at"),
        }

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
    ) -> Record:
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
        Record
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
            "source_repository": str(repo),
            "owner": self.runtime.owner,
            "reproducible": False,
        }
        manifest = metadata.apply(data, self.category, self.runtime.now)
        root = validated_root(self.root)
        if source is not None:
            source = source.absolute()
            _validate_source(source, root, repo.absolute())
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with locked(root):
            if source is not None:
                check_move(source, self.runtime.inspect)
            self._install(manifest, source)
        return self._report(manifest)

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
    ) -> Record:
        """Replace metadata atomically and optionally promote a whole task.

        Parameters
        ----------
        metadata : Metadata
            Explicit field changes.
        to : Category, optional
            Destination category.

        Returns
        -------
        Record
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
            data = metadata.apply(dict(self.read()), target.category, self.runtime.now)
            self._promote(target, data)
            return target._report(data)

    def _promote(self, target: Task, data: Manifest) -> None:
        """Restore the directory on any pre-installation failure."""
        source = self.resolve_path()
        destination = target.resolve_path()
        if self != target:
            if self.category is Category.RECOVERY:
                msg = "Cannot downgrade recovery retention"
                raise ValueError(msg)
            check_move(source, self.runtime.inspect)
            source.rename(target._prepare())
        try:
            _replace(destination, data)
        except (OSError, ValueError):
            if self != target:
                destination.rename(source)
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


def check_move(source: Path, inspect: cabc.Callable[[Path], Inspection]) -> None:
    """Require inactivity while allowing unpublished standalone repositories.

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
    blockers = [b for b in inspect(source).blockers if not b.startswith("git:")]
    if blockers:
        raise ValueError(blockers)
