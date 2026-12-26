"""Observe Linux processes that depend on a scratch task.

The read-only ``users`` adapter supplies blockers to ``scratch_inspect``.
It checks accessible working directories, file descriptors, file-backed
mappings and inotify watches for the specified user. Linux cannot spell a
path of more than 4,095 bytes, so such a user is judged by device and inode.
Denied probes of the account's own user manager are not gaps: see
``scratch_user_manager``.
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
class ManagerPort:
    """Ask for the account's user manager, and report what came of asking.

    Attributes
    ----------
    ask : callable
        Return the manager of an account, or why there is no usable answer.
    record : callable
        Receive the outcome of each inspection that asked.
    """

    ask: cabc.Callable[
        [int], scratch_user_manager.UserManager | scratch_user_manager.Miss
    ]
    record: cabc.Callable[[scratch_user_manager.Recognition], None]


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
    manager : ManagerPort, optional
        Ask about the user manager. Without it none is recognized.
    """

    uid: int
    reviewed_pids: tuple[int, ...] = ()
    task_fd: int | None = None
    manager: ManagerPort | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class _Seen:
    """Record what probing one process showed."""

    proc: Path
    busy: bool
    gaps: _Gaps

    def unreviewed(self, reviewed: tuple[int, ...]) -> bool:
        """Tell whether a gap remains for the operator to account for."""
        found = self.gaps.denied or self.gaps.undecided
        return found and not self.busy and int(self.proc.name) not in reviewed

    def incomplete(self, reviewed: tuple[int, ...], exempt: frozenset[Path]) -> bool:
        """Tell whether to report the gap: only a bare denial is passed over."""
        passed_over = self.proc in exempt and not self.gaps.undecided
        return self.unreviewed(reviewed) and not passed_over


def _observe(
    proc: Path,
    root: Path,
    identities: set[tuple[int, int]],
    watched: _Identities,
) -> _Seen:
    """Probe everything that can show one process using the task."""
    gaps = _Gaps()
    busy = _busy(proc, root, watched, gaps)
    with _probe(gaps):
        busy = busy or _mapped(proc, identities)
    return _Seen(proc, busy, gaps)


def _exempt(
    listed: cabc.Mapping[Path, scratch_user_manager.Process | None],
    seen: list[_Seen],
    scope: Scope,
) -> frozenset[Path]:
    """Ask about the user manager only if a denial awaits a review."""
    awaiting = any(
        item.unreviewed(scope.reviewed_pids) and not item.gaps.undecided
        for item in seen
    )
    if not awaiting or scope.manager is None:
        return frozenset()
    answer = scope.manager.ask(scope.uid)
    if isinstance(answer, str):
        scope.manager.record(answer)
        return frozenset()
    choice = scratch_user_manager.choose(listed, answer)
    confirmed = scratch_user_manager.confirm_in_proc(listed, choice, answer.cgroup)
    found, outcome = scratch_user_manager.assess(confirmed)
    scope.manager.record(outcome)
    return found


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


def users(
    root: Path,
    identities: set[tuple[int, int]],
    procfs: Path,
    scope: Scope,
) -> cabc.Iterator[Blocker]:
    """Report observable users of a task at the time of inspection.

    Parameters
    ----------
    root : Path
        Absolute task location.
    identities : set[tuple[int, int]]
        Device and inode pairs from the inspected tree.
    procfs : Path
        Linux process filesystem.
    scope : Scope
        Account and manually reviewed gaps. Observed activity always blocks.

    Yields
    ------
    Blocker
        Activity and unreviewed inspection gaps. A gap is a denied probe, or
        a path too long to read that is not a scanned identity and is either on
        a scanned device or met when nothing was scanned. Exited processes and
        vanished descriptors are ignored, as are denied probes of a recognized
        user manager or PAM helper.
    """
    watched = _watched_identities(identities, procfs, scope)
    if not (procfs / "self/fd").is_dir():
        yield Blocker(BlockerKind.PROCFS)
        return
    # Identify each process before probing it, so that a reused PID shows.
    listed = {
        proc: scratch_user_manager.process(proc)
        for proc in _owned_processes(procfs, scope.uid)
    }
    seen = [_observe(proc, root, identities, watched) for proc in listed]
    exempt = _exempt(listed, seen, scope)
    for item in seen:
        if item.busy:
            yield Blocker(BlockerKind.PROCESS, item.proc.name)
        elif item.incomplete(scope.reviewed_pids, exempt):
            yield Blocker(BlockerKind.INCOMPLETE, item.proc.name)
