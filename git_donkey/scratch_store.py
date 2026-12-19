"""Filesystem boundary for single-task scratch transactions."""

from __future__ import annotations

import dataclasses
import datetime as dt
import getpass
import tempfile
import tomllib
import typing as typ
from pathlib import Path

import tomli_w

from git_donkey.scratch_policy import Category, validate_manifest, validate_task

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey.scratch_inspect import Inspection

type Record = dict[str, object]
_MANIFEST = "scratch.toml"


@dataclasses.dataclass(frozen=True, slots=True)
class Metadata:
    """Optional edits to a task, with omitted fields preserved on update."""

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

    def apply(self, data: Record, category: Category, now: dt.datetime) -> None:
        """Apply explicit edits and validate the resulting record.

        Parameters
        ----------
        data : Record
            Working copy of the manifest.
        category : Category
            Intended destination.
        now : datetime.datetime
            UTC origin for the requested lifetime.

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
        validate_manifest(data, category)

    def _lifetime(self, data: Record, now: dt.datetime) -> None:
        """Apply the default once and reset expiry only on explicit renewal."""
        if self.hours is not None or "created_at" not in data:
            hours = 48 if self.hours is None else self.hours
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


@dataclasses.dataclass(frozen=True, slots=True)
class Task:
    """A single named item in a sidecar, with no glob expansion."""

    root: Path
    category: Category
    name: str

    @property
    def path(self) -> Path:
        """Absolute task path after checking the whole chain."""
        validate_task(self.name)
        path = self.root / self.category.value / self.name
        _direct(path)
        return path

    def read(self) -> Record:
        """Load a classified item.

        Returns
        -------
        Record
            Validated version-one manifest.

        Raises
        ------
        ValueError
            If the request or task is unsafe or invalid.
        """
        manifest = self.path / _MANIFEST
        _direct(manifest)
        if not manifest.is_file():
            msg = f"Missing regular manifest at {manifest}"
            raise ValueError(msg)
        data = tomllib.loads(manifest.read_text(encoding="utf-8"))
        validate_manifest(data, self.category)
        return data

    def _report(self, data: Record) -> Record:
        """Return paths and retention details without exposing arbitrary metadata."""
        return {
            "sidecar": str(self.root),
            "category": self.category.value,
            "path": str(self.path),
            "manifest": str(self.path / _MANIFEST),
            "retention": data["retention"],
            "expires_at": data.get("expires_at"),
        }

    def _prepare(self) -> Path:
        """Create private parents without replacing an existing task."""
        destination = self.path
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
            Reviewed migration source to rename into the task.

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
            "owner": getpass.getuser(),
            "reproducible": False,
        }
        metadata.apply(data, self.category, dt.datetime.now(dt.UTC))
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
        return self._report(data)

    def update(
        self,
        metadata: Metadata,
        to: Category | None,
        inspect: cabc.Callable[[Path], Inspection],
    ) -> Record:
        """Replace metadata atomically and optionally promote a whole task.

        Parameters
        ----------
        metadata : Metadata
            Explicit field changes.
        to : Category, optional
            Destination category.
        inspect : callable
            Activity and worktree inspection port.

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
        data = self.read()
        target = dataclasses.replace(self, category=to or self.category)
        metadata.apply(data, target.category, dt.datetime.now(dt.UTC))
        if self != target:
            if self.category is Category.RECOVERY:
                msg = "Cannot downgrade recovery retention"
                raise ValueError(msg)
            check_move(self.path, inspect)
            self.path.rename(target._prepare())
        try:
            _replace(target.path, data)
        except (OSError, ValueError):
            if self != target:
                target.path.rename(self.path)
            raise
        return target._report(data)


def _replace(path: Path, data: Record) -> None:
    """Install a complete manifest with a same-directory rename."""
    with tempfile.TemporaryDirectory(dir=path) as staging:
        pending = Path(staging) / _MANIFEST
        pending.write_bytes(tomli_w.dumps(data).encode())
        pending.replace(path / _MANIFEST)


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
