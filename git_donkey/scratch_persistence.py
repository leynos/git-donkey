"""Persist versioned scratch manifests under the caller's sidecar lock.

The scratch store uses this adapter for exclusive creation, validated
reads and atomic replacement. Shared path checks reject redirected entries
before either the transaction or the manifest reader accesses them.
"""

import collections.abc as cabc
import contextlib
import dataclasses
import errno
import os
import stat
import tempfile
import tomllib
import typing as typ
from pathlib import Path

import tomli_w

from git_donkey.scratch_manifest import Manifest, validate_manifest
from git_donkey.scratch_policy import Category

_MANIFEST = "scratch.toml"
# A missing entry, a link, a non-directory or a socket in either position.
_NOT_A_FILE = frozenset({errno.ENOENT, errno.ELOOP, errno.ENOTDIR, errno.ENXIO})


class ManifestReader(typ.Protocol):
    """Load one task's manifest, optionally through a directory already held."""

    def __call__(
        self, path: Path, category: Category, /, directory: int | None = None
    ) -> Manifest:
        """Return the validated manifest of the task at ``path``."""
        ...


def _direct(path: Path) -> None:
    """Reject redirected sidecar components, including dangling links."""
    if path.is_symlink() or path.resolve() != path:
        msg = f"Refusing redirected path {path}"
        raise ValueError(msg)


def _read(path: Path, category: Category, directory: int | None = None) -> Manifest:
    """Load the manifest from the file opened beneath the task directory."""
    # The path check explains an ordinary redirection. The descriptor checks
    # decide, because a writer outside the lock can swap the entry in between.
    manifest = path / _MANIFEST
    _direct(manifest)
    try:
        with _open_manifest(path, directory) as stream:
            data = tomllib.load(stream)
    except OSError as exc:
        if exc.errno not in _NOT_A_FILE:
            raise
        raise ValueError(_missing(manifest)) from exc
    return validate_manifest(data, category)


def _missing(manifest: Path) -> str:
    """Word the refusal for any entry that is not a regular manifest."""
    return f"Missing regular manifest at {manifest}"


def _require_regular(fd: int, manifest: Path) -> None:
    """Judge the opened file, not the path it was opened from."""
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        raise ValueError(_missing(manifest))


@contextlib.contextmanager
def _open_manifest(path: Path, directory: int | None) -> cabc.Generator[typ.BinaryIO]:
    """Open a regular file only, following no link and awaiting no FIFO writer."""
    held = directory
    if held is None:
        held = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(
            _MANIFEST, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=held
        )
        try:
            _require_regular(fd, path / _MANIFEST)
            stream = os.fdopen(fd, "rb")
        except (OSError, ValueError):
            os.close(fd)
            raise
        with stream:
            yield stream
    finally:
        if directory is None:
            os.close(held)


def _encode(data: Manifest) -> bytes:
    """Serialize a verified record for the binary manifest stream."""
    return tomli_w.dumps(data).encode("utf-8")


def _exclusive(
    path: Path, data: Manifest, *, encode: cabc.Callable[[Manifest], bytes] = _encode
) -> None:
    """Remove only a partial manifest that this call created."""
    manifest = path / _MANIFEST
    stream = manifest.open("xb")
    try:
        with stream:
            stream.write(encode(data))
    except (OSError, ValueError):
        manifest.unlink(missing_ok=True)
        raise


def _replace(
    path: Path, data: Manifest, *, encode: cabc.Callable[[Manifest], bytes] = _encode
) -> None:
    """Make the atomic replacement the last fallible installation step."""
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=path, delete=False) as stream:
            pending = Path(stream.name)
            stream.write(encode(data))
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

    read: ManifestReader = _read
    replace: cabc.Callable[[Path, Manifest], None] = _replace
    install: cabc.Callable[[Path, Manifest], None] = _exclusive
