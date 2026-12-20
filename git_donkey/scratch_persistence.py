"""Persist versioned scratch manifests under the caller's sidecar lock.

The scratch store uses this adapter for exclusive creation, validated
reads and atomic replacement. Shared path checks reject redirected entries
before either the transaction or the manifest reader accesses them.
"""

import collections.abc as cabc
import dataclasses
import tempfile
import tomllib
from pathlib import Path

import tomli_w

from git_donkey.scratch_manifest import Manifest, validate_manifest
from git_donkey.scratch_policy import Category

_MANIFEST = "scratch.toml"


def _direct(path: Path) -> None:
    """Reject redirected sidecar components, including dangling links."""
    if path.is_symlink() or path.resolve() != path:
        msg = f"Refusing redirected path {path}"
        raise ValueError(msg)


def _read(path: Path, category: Category) -> Manifest:
    """Load the selected manifest without following redirections."""
    manifest = path / _MANIFEST
    _direct(manifest)
    if not manifest.is_file():
        msg = f"Missing regular manifest at {manifest}"
        raise ValueError(msg)
    data = tomllib.loads(manifest.read_text(encoding="utf-8"))
    return validate_manifest(data, category)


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

    read: cabc.Callable[[Path, Category], Manifest] = _read
    replace: cabc.Callable[[Path, Manifest], None] = _replace
    install: cabc.Callable[[Path, Manifest], None] = _exclusive
