"""Read-only filesystem and process observations for scratch retirement.

``classify`` identifies migration sources. ``inspect_tree`` fingerprints their
contents and collects process blockers from ``scratch_process``. The
``scratch_review`` module consumes the resulting ``Inspection``.
"""

import collections.abc as cabc
import dataclasses
import hashlib
import os
import re
import stat
from pathlib import Path

from git_donkey import scratch_process


@dataclasses.dataclass(slots=True)
class Inspection:
    """Bind the cleanup review to one observed tree.

    Attributes
    ----------
    size : int
        Logical size of all regular files, in bytes.
    digest : str
        Fingerprint of names, identities, metadata and file contents.
    entries : dict[Path, tuple[int, int]]
        Absolute names mapped to the device and inode approved for removal.
    contents : dict[Path, bytes]
        SHA-256 digests to compare under file leases before unlinking.
    git_state : list[str]
        Git checkouts and databases requiring separate publication checks.
    blockers : list[str]
        Reasons to retain this tree. Only standalone Git databases can be
        migrated as ordinary data, identified by the 'git:' prefix.

    """

    size: int = 0
    digest: str = ""
    entries: dict[Path, tuple[int, int]] = dataclasses.field(default_factory=dict)
    contents: dict[Path, bytes] = dataclasses.field(default_factory=dict)
    git_state: list[str] = dataclasses.field(default_factory=list)
    blockers: list[str] = dataclasses.field(default_factory=list)


def _directory_kind(path: Path) -> str:
    """Treat even a broken Git pointer as managed and never follow it."""
    marker = path / ".git"
    if marker.is_symlink() or marker.is_file():
        return "worktree"
    if marker.exists():
        return "repository"
    if (path / "HEAD").exists() and (path / "objects").exists():
        return "repository"
    return "directory"


def classify(path: Path) -> str:
    """Classify a migration source without following a symbolic link.

    Parameters
    ----------
    path : Path
        Existing source to inventory.

    Returns
    -------
    str
        One of worktree, repository, directory, file, symlink or special.

    """
    mode = path.lstat().st_mode
    if stat.S_ISLNK(mode):
        return "symlink"
    if stat.S_ISREG(mode):
        return "file"
    if stat.S_ISDIR(mode):
        return _directory_kind(path)
    return "special"


def _note_git(path: Path, kind: str, report: Inspection) -> None:
    """Never execute Git in an untrusted tree or infer publication from refs."""
    if kind == "worktree" or (path / "worktrees").exists():
        reason = f"Git worktree registration at {path}"
    else:
        reason = f"git: {path} needs publication and working-state review"
    report.git_state.append(reason)
    report.blockers.append(reason)


_MOUNTINFO = Path("/proc/self/mountinfo")


def _mounts() -> set[Path]:
    """Include same-device bind mounts omitted by the portable mount probe."""
    if not _MOUNTINFO.exists():
        return set()
    points = set()
    for line in _MOUNTINFO.read_bytes().splitlines():
        field = os.fsdecode(line.split()[4])
        points.add(Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), field)))
    return points


def _walk(root: Path) -> cabc.Iterator[tuple[Path, str]]:
    """Traverse real directories in stable order without crossing mounts."""
    mounts = _mounts()
    pending = [root]
    while pending:
        path = pending.pop()
        kind = "mount" if path in mounts else classify(path)
        if kind in {"symlink", "special", "mount"} or path.is_mount():
            yield path, "unsafe"
            continue
        yield path, kind
        if kind == "file":
            continue
        pending.extend(sorted(path.iterdir(), reverse=True))


def inspect_tree(
    path: Path, *, procfs: Path = Path("/proc"), uid: int | None = None
) -> Inspection:
    """Inspect one task or migration source without modifying it.

    Parameters
    ----------
    path : Path
        Existing task directory or individual artefact.
    procfs : Path, optional
        Process filesystem for user and watcher checks.
    uid : int, optional
        User to inspect. Defaults to the current user.

    Returns
    -------
    Inspection
        A review fingerprint and observed blockers. Process observations
        cover accessible same-user procfs entries at inspection time only.

    """
    root = path.absolute()
    report = _tree(root)
    identities = set(report.entries.values())
    owner = os.getuid() if uid is None else uid
    report.blockers.extend(scratch_process.users(root, identities, procfs, owner))
    return report


def _tree(root: Path) -> Inspection:
    """Return blockers and a fingerprint that survives quarantine renames."""
    report = Inspection()
    digest = hashlib.sha256()
    for entry, kind in _walk(root):
        if kind == "unsafe":
            report.blockers.append(f"Unsafe entry or mount at {entry}")
            continue
        if kind in {"worktree", "repository"}:
            _note_git(entry, kind, report)
        info = entry.lstat()
        report.entries[entry] = (info.st_dev, info.st_ino)
        digest.update(os.fsencode(entry.relative_to(root)) + b"\0")
        digest.update(f"{info.st_dev}:{info.st_ino}:{info.st_mode}:".encode())
        digest.update(f"{info.st_size}:{info.st_mtime_ns}:".encode())
        if entry != root:
            digest.update(f"{info.st_ctime_ns}:".encode())
        if stat.S_ISREG(info.st_mode):
            report.size += info.st_size
            with os.fdopen(_no_links(entry, os.O_RDONLY), "rb") as stream:
                content = hashlib.file_digest(stream, "sha256").digest()
                report.contents[entry] = content
                digest.update(content)
    report.digest = digest.hexdigest()
    return report


def _no_links(name: Path, flags: int) -> int:
    """Reject a symlink substituted between enumeration and opening a file."""
    return os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)
