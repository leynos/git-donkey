"""Observe Linux processes that depend on a scratch task.

The read-only ``survey`` adapter records, for ``scratch_inspect``, what probing
each process showed; the resulting ``Survey`` states the blockers. It checks
accessible working directories, file descriptors, file-backed mappings and
inotify watches for the specified user. Linux cannot spell a path of more than
4,095 bytes, so such a user is judged by device and inode. It only reads
``/proc``. A caller may exempt processes from the gap for a denied probe, as
``scratch_recognition`` does for the account's own user manager and its
helper.
"""

import collections.abc as cabc
import contextlib
import dataclasses
import errno
import os
import re
from pathlib import Path

from git_donkey import scratch_user_manager
from git_donkey.scratch_blockers import Blocker, BlockerKind
from git_donkey.scratch_recognition import Process

_WATCH = re.compile(rb"inotify wd:\w+ ino:(\w+) sdev:(\w+) ")


def _watches(info: Path, identities: set[tuple[int, int]]) -> bool:
    """Compare the kernel's raw device numbers and inode pairs."""
    return any(
        (int(device, 16), int(inode, 16)) in identities
        for inode, device in _WATCH.findall(info.read_bytes())
    )


@dataclasses.dataclass(frozen=True, slots=True)
class _Identities:
    """Separate stat device numbers from the kernel encoding in fdinfo."""

    files: set[tuple[int, int]]
    watches: set[tuple[int, int]]
    transaction_entry: Path | None


class _UndecidedError(Exception):
    """Signal evidence that places a process neither in nor outside the task."""


def _uses_unnamed(link: Path, identities: set[tuple[int, int]]) -> bool:
    """Judge a target by identity alone, or raise if that cannot decide."""
    info = link.stat()
    if (info.st_dev, info.st_ino) in identities:
        return True
    # The scan skips mounts, so it can miss a device. It reports each one as
    # unsafe, which refuses the task whatever is concluded here.
    devices = {device for device, _ in identities}
    if devices and info.st_dev not in devices:
        return False
    raise _UndecidedError


def _uses_task(fd: Path, root: Path, identities: _Identities) -> bool:
    """Resolve ordinary descriptors by path and anonymous watches by inode."""
    try:
        target = fd.readlink()
    except OSError as error:
        if error.errno != errno.ENAMETOOLONG:
            raise
        return _uses_unnamed(fd, identities.files)
    if str(target) == "anon_inode:inotify":
        return _watches(fd.parent.parent / "fdinfo" / fd.name, identities.watches)
    if target.is_relative_to(root):
        return True
    info = fd.stat()
    return (info.st_dev, info.st_ino) in identities.files


_MAPPING = re.compile(
    rb"^[0-9a-f]+-[0-9a-f]+ \S+ [0-9a-f]+ ([0-9a-f]+):([0-9a-f]+) ([1-9][0-9]*) ",
    re.MULTILINE,
)


def _mapped(proc: Path, identities: set[tuple[int, int]]) -> bool:
    """Match file-backed mappings by device and inode, even after a rename."""
    mappings = _MAPPING.findall((proc / "maps").read_bytes())
    return any(
        (os.makedev(int(major, 16), int(minor, 16)), int(inode)) in identities
        for major, minor, inode in mappings
    )


def _watch_identity(identity: tuple[int, int]) -> tuple[int, int]:
    """Convert userspace dev_t to the kernel representation in fdinfo."""
    device, inode = identity
    return (os.major(device) << 20) | os.minor(device), inode


@dataclasses.dataclass(slots=True)
class _Gaps:
    """Keep the two kinds of gap apart: only a denial can be passed over."""

    denied: bool = False
    undecided: bool = False


@contextlib.contextmanager
def _probe(gaps: _Gaps) -> cabc.Generator[None]:
    """Ignore exits and vanished descriptors, but remember inspection gaps."""
    try:
        yield
    except (FileNotFoundError, ProcessLookupError):
        return
    except PermissionError:
        gaps.denied = True
    except _UndecidedError:
        gaps.undecided = True


def _busy(proc: Path, root: Path, identities: _Identities, gaps: _Gaps) -> bool:
    """Continue checking other evidence even after an inaccessible probe."""
    with _probe(gaps):
        if _uses_task(proc / "cwd", root, identities):
            return True
    with _probe(gaps):
        for fd in (proc / "fd").iterdir():
            if fd == identities.transaction_entry:
                continue
            with _probe(gaps):
                if _uses_task(fd, root, identities):
                    return True
    return False


def _owned_processes(procfs: Path, uid: int) -> cabc.Iterator[Path]:
    """Filter accessible PID directories before checking live resources."""
    for proc in procfs.iterdir():
        with contextlib.suppress(FileNotFoundError, ProcessLookupError):
            if proc.name.isdecimal() and proc.stat().st_uid == uid:
                yield proc


@dataclasses.dataclass(frozen=True, slots=True)
class Scope:
    """Select the process owner and the gaps reviewed by the operator.

    Attributes
    ----------
    uid : int
        Account whose processes are checked.
    reviewed_pids : tuple of int
        Manually reviewed inspection gaps for this invocation.
    task_fd : int, optional
        Open task directory held by this process for the duration of update.
    """

    uid: int
    reviewed_pids: tuple[int, ...] = ()
    task_fd: int | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Seen:
    """Record what probing one process showed.

    Attributes
    ----------
    proc : Path
        The process's directory in the process filesystem.
    busy : bool
        Whether it was seen to use the task.
    denied : bool
        Whether the kernel denied a probe.
    undecided : bool
        Whether a path could be placed neither in nor outside the task.
    """

    proc: Path
    busy: bool
    denied: bool = False
    undecided: bool = False

    def unreviewed(self, reviewed: tuple[int, ...]) -> bool:
        """Tell whether a gap remains for the operator to account for."""
        found = self.denied or self.undecided
        return found and not self.busy and int(self.proc.name) not in reviewed

    def incomplete(self, reviewed: tuple[int, ...], exempt: frozenset[int]) -> bool:
        """Tell whether to report the gap: only a bare denial is passed over."""
        passed_over = int(self.proc.name) in exempt and not self.undecided
        return self.unreviewed(reviewed) and not passed_over


@dataclasses.dataclass(frozen=True, slots=True)
class Survey:
    """Hold what one reading of the process filesystem showed.

    Attributes
    ----------
    listed : mapping of int to Process or None
        Each of the account's processes by PID, identified before it was probed.
    seen : tuple of Seen
        What probing each of them showed, in the order listed.
    usable : bool
        Whether there was a process filesystem to read.
    """

    listed: cabc.Mapping[int, Process | None] = dataclasses.field(default_factory=dict)
    seen: tuple[Seen, ...] = ()
    usable: bool = True

    def awaiting_review(self, reviewed_pids: tuple[int, ...]) -> bool:
        """Tell whether a bare denial remains, which an exemption could lift.

        Parameters
        ----------
        reviewed_pids : tuple of int
            Manually reviewed inspection gaps.

        Returns
        -------
        bool
            Whether some unused, unreviewed process has a denial and nothing
            undecided.
        """
        return any(
            item.unreviewed(reviewed_pids) and not item.undecided for item in self.seen
        )

    def state_blockers(
        self,
        reviewed_pids: tuple[int, ...],
        exempt: frozenset[int] = frozenset(),
    ) -> cabc.Iterator[Blocker]:
        """State the users of the task and the gaps left to review.

        Parameters
        ----------
        reviewed_pids : tuple of int
            Manually reviewed inspection gaps. Observed activity always blocks.
        exempt : frozenset of int, optional
            Processes whose denied probes are not gaps.

        Yields
        ------
        Blocker
            Activity and unreviewed inspection gaps, or the lack of a process
            filesystem.
        """
        if not self.usable:
            yield Blocker(BlockerKind.PROCFS)
            return
        for item in self.seen:
            if item.busy:
                yield Blocker(BlockerKind.PROCESS, item.proc.name)
            elif item.incomplete(reviewed_pids, exempt):
                yield Blocker(BlockerKind.INCOMPLETE, item.proc.name)


def _observe(
    proc: Path,
    root: Path,
    identities: set[tuple[int, int]],
    watched: _Identities,
) -> Seen:
    """Probe everything that can show one process using the task."""
    gaps = _Gaps()
    busy = _busy(proc, root, watched, gaps)
    with _probe(gaps):
        busy = busy or _mapped(proc, identities)
    return Seen(proc, busy, gaps.denied, gaps.undecided)


def _watched_identities(
    identities: set[tuple[int, int]], procfs: Path, scope: Scope
) -> _Identities:
    """Bind the scanned identities to one transaction descriptor in this PID."""
    entry = None
    if scope.task_fd is not None:
        entry = procfs / str(os.getpid()) / "fd" / str(scope.task_fd)
    return _Identities(
        identities, {_watch_identity(identity) for identity in identities}, entry
    )


def survey(
    root: Path,
    identities: set[tuple[int, int]],
    procfs: Path,
    scope: Scope,
) -> Survey:
    """Read what shows each of the account's processes using a task.

    Nothing but ``procfs`` is read, and nothing is changed.

    Parameters
    ----------
    root : Path
        Absolute task location.
    identities : set[tuple[int, int]]
        Device and inode pairs from the inspected tree.
    procfs : Path
        Linux process filesystem.
    scope : Scope
        Account and transaction handle.

    Returns
    -------
    Survey
        A gap is a denied probe, or a path too long to read that is not a
        scanned identity and is either on a scanned device or met when nothing
        was scanned. Exited processes and vanished descriptors are ignored.
    """
    watched = _watched_identities(identities, procfs, scope)
    if not (procfs / "self/fd").is_dir():
        return Survey(usable=False)
    # Identify each process before probing it, so that a reused PID shows.
    owned = tuple(_owned_processes(procfs, scope.uid))
    listed = {int(proc.name): scratch_user_manager.process(proc) for proc in owned}
    seen = tuple(_observe(proc, root, identities, watched) for proc in owned)
    return Survey(listed, seen)
