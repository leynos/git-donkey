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
from git_donkey.scratch_policy import Blocker, BlockerKind
from git_donkey.scratch_review import Observation


@dataclasses.dataclass(slots=True)
class Inspection(Observation):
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
    git_state : list[Blocker]
        Git checkouts and databases requiring separate publication checks.
    hazards : list[Blocker]
        Reasons that block even an intact move.
    publication : list[Blocker]
        Additional publication checks needed before deletion.

    """

    entries: dict[Path, tuple[int, int]] = dataclasses.field(default_factory=dict)
    contents: dict[Path, bytes] = dataclasses.field(default_factory=dict)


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

    Raises
    ------
    OSError
        If the filesystem entry cannot be inspected.

    """
    mode = path.lstat().st_mode
    if stat.S_ISLNK(mode):
        return "symlink"
    if stat.S_ISREG(mode):
        return "file"
    if stat.S_ISDIR(mode):
        return _directory_kind(path)
    return "special"


def _note_git(path: Path, kind: str, report: Inspection, root: Path) -> None:
    """Never execute Git in an untrusted tree or infer publication from refs."""
    if kind == "worktree" or (path / "worktrees").exists():
        reason = Blocker(BlockerKind.WORKTREE, str(path.relative_to(root)))
        report.hazards.append(reason)
    else:
        reason = Blocker(BlockerKind.PUBLICATION, str(path.relative_to(root)))
        report.publication.append(reason)
    report.git_state.append(reason)


def _mounts(procfs: Path) -> set[Path]:
    """Include same-device bind mounts omitted by the portable mount probe."""
    table = procfs / "self/mountinfo"
    points = set()
    for line in table.read_bytes().splitlines():
        field = os.fsdecode(line.split()[4])
        points.add(Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), field)))
    return points


def _walk(root: Path, procfs: Path) -> cabc.Iterator[tuple[Path, str]]:
    """Traverse real directories in stable order without crossing mounts."""
    mounts = _mounts(procfs)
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
    path: Path,
    *,
    procfs: Path,
    uid: int,
    reviewed_pids: tuple[int, ...] = (),
) -> Inspection:
    """Inspect one task or migration source without modifying it.

    Parameters
    ----------
    path : Path
        Existing task directory or individual artefact.
    procfs : Path
        Process filesystem for user and watcher checks.
    uid : int
        User to inspect.
    reviewed_pids : tuple of int
        Permission gaps the operator has checked independently.

    Returns
    -------
    Inspection
        A review fingerprint and observed blockers. Process observations
        cover accessible same-user procfs entries at inspection time only.

    Raises
    ------
    OSError
        If the mount table or task tree cannot be read.

    """
    root = path.absolute()
    report = _tree(root, procfs)
    identities = set(report.entries.values())
    report.hazards.extend(
        scratch_process.users(
            root, identities, procfs, scratch_process.Scope(uid, reviewed_pids)
        )
    )
    return report


def _tree(root: Path, procfs: Path) -> Inspection:
    """Return blockers and a fingerprint that survives quarantine renames."""
    report = Inspection()
    digest = hashlib.sha256()
    for entry, kind in _walk(root, procfs):
        if kind == "unsafe":
            report.hazards.append(
                Blocker(BlockerKind.UNSAFE, str(entry.relative_to(root)))
            )
            continue
        if kind in {"worktree", "repository"}:
            _note_git(entry, kind, report, root)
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


_MESSAGES = {
    BlockerKind.WORKTREE: "Git worktree registration at {path}",
    BlockerKind.PUBLICATION: "git: {path} needs publication and working-state review",
    BlockerKind.UNSAFE: "Unsafe entry or mount at {path}",
    BlockerKind.PROCFS: "Process inspection requires procfs",
    BlockerKind.PROCESS: "Process {ref} uses {root}",
    BlockerKind.INCOMPLETE: "Process inspection incomplete for PID {ref}",
    BlockerKind.RETENTION: "{ref}",
    BlockerKind.UNCLASSIFIED: "Unclassified paths in sidecar",
}


def explain(root: Path, reasons: list[Blocker]) -> list[str]:
    """Render review evidence relative to the inspected location.

    Parameters
    ----------
    root : Path
        Inspected source or task directory.
    reasons : list of Blocker
        Observed dependencies and retention decisions.

    Returns
    -------
    list of str
        CLI diagnostics in observation order.
    """
    return [
        _MESSAGES[item.kind].format(
            root=root, ref=item.reference, path=root / item.reference
        )
        for item in reasons
    ]
