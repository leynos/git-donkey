"""Read-only filesystem and process observations for scratch retirement."""

import collections.abc as cabc
import dataclasses
import hashlib
import os
import re
import stat
from pathlib import Path


@dataclasses.dataclass(slots=True)
class Inspection:
    """Bind the cleanup review to one observed tree.

    Attributes
    ----------
    size : int
        Logical size of all regular files, in bytes.
    digest : str
        Fingerprint of names, identities, metadata and file contents.
    git_state : list[str]
        Git checkouts and databases requiring separate publication checks.
    blockers : list[str]
        Reasons to retain this tree. Only standalone Git databases can be
        migrated as ordinary data, identified by the 'git:' prefix.

    """

    size: int = 0
    digest: str = ""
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


def _tree(root: Path, report: Inspection) -> cabc.Iterator[Path]:
    """Traverse real directories in stable order without crossing mounts."""
    mounts = _mounts()
    pending = [root]
    while pending:
        path = pending.pop()
        kind = "mount" if path in mounts else classify(path)
        if kind in {"symlink", "special", "mount"} or path.is_mount():
            report.blockers.append(f"Unsafe entry or mount at {path}")
            continue
        yield path
        if kind == "file":
            continue
        if kind in {"worktree", "repository"}:
            _note_git(path, kind, report)
        pending.extend(sorted(path.iterdir(), reverse=True))


_WATCH = re.compile(rb"inotify wd:\w+ ino:(\w+) sdev:(\w+) ")


def _watches(info: Path, identities: set[tuple[int, int]]) -> bool:
    """Compare the kernel's raw device numbers and inode pairs."""
    return any(
        (int(device, 16), int(inode, 16)) in identities
        for inode, device in _WATCH.findall(info.read_bytes())
    )


def _uses_task(fd: Path, root: Path, identities: set[tuple[int, int]]) -> bool:
    """Resolve ordinary descriptors by path and anonymous watches by inode."""
    target = fd.readlink()
    if str(target) == "anon_inode:inotify":
        return _watches(fd.parent.parent / "fdinfo" / fd.name, identities)
    return target.is_relative_to(root)


def _busy(proc: Path, root: Path, identities: set[tuple[int, int]]) -> bool:
    """Check accessible files and watches, tolerating disappearing descriptors."""
    if proc.joinpath("cwd").readlink().is_relative_to(root):
        return True
    for fd in (proc / "fd").iterdir():
        try:
            if _uses_task(fd, root, identities):
                return True
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    return False


def _users(root: Path, identities: set[tuple[int, int]]) -> cabc.Iterator[str]:
    """Report observable users, leaving inaccessible processes to human review."""
    procfs = Path("/proc")
    if not (procfs / "self/fd").is_dir():
        yield "Process inspection requires procfs"
        return
    for proc in procfs.iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            if proc.stat().st_uid == os.getuid() and _busy(proc, root, identities):
                yield f"Process {proc.name} uses {root}"
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue


def inspect_tree(path: Path) -> Inspection:
    """Inspect one task or migration source without modifying it.

    Parameters
    ----------
    path : Path
        Existing task directory or individual artefact.

    Returns
    -------
    Inspection
        A review fingerprint and observed blockers. Process observations
        cover accessible same-user procfs entries at inspection time only.

    """
    root = path.absolute()
    report = Inspection()
    digest = hashlib.sha256()
    identities = set()
    for entry in _tree(root, report):
        info = entry.lstat()
        identities.add(_watch_identity(info))
        digest.update(os.fsencode(entry) + b"\0")
        digest.update(f"{info.st_dev}:{info.st_ino}:{info.st_ctime_ns}:".encode())
        if stat.S_ISREG(info.st_mode):
            report.size += info.st_size
            with os.fdopen(_no_links(entry, os.O_RDONLY), "rb") as stream:
                digest.update(hashlib.file_digest(stream, "sha256").digest())
    report.digest = digest.hexdigest()
    report.blockers.extend(_users(root, identities))
    return report


def _no_links(name: Path, flags: int) -> int:
    """Reject a symlink substituted between enumeration and opening a file."""
    return os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


def _watch_identity(info: os.stat_result) -> tuple[int, int]:
    """Convert userspace dev_t to the kernel representation in fdinfo."""
    device = (os.major(info.st_dev) << 20) | os.minor(info.st_dev)
    return device, info.st_ino
