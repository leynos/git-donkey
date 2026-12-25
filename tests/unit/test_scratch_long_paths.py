"""Inspect processes that hold paths too long for Linux to spell.

``readlink`` on a ``/proc`` entry fails with ``ENAMETOOLONG`` once the path it
names passes 4,095 bytes. A child process builds such a path with relative
calls, holds a directory or a file there, and removes it again when its input
closes. The process table used here lists that child alone, so other processes
on the host cannot change a result.
"""

import collections.abc as cabc
import contextlib
import dataclasses
import datetime as dt
import errno
import json
import os
import subprocess  # ruff: ignore[suspicious-subprocess-import] - a child must hold the path
import sys
import tempfile
import typing as typ
from pathlib import Path

import pytest

from git_donkey import scratch_process as processes
from git_donkey.scratch import Inputs, main
from git_donkey.scratch_blockers import Blocker, BlockerKind
from git_donkey.scratch_inspect import inspect_source

_HOLDER = """
import json, os, sys

base, kind = sys.argv[1:]
name, depth, fd = "d" * 200, 0, None
os.chdir(base)
try:
    while depth * (len(name) + 1) <= 4200:
        os.mkdir(name)
        os.chdir(name)
        depth += 1
    if kind == "fd":
        fd = os.open("held", os.O_CREAT | os.O_RDONLY, 0o600)
        entry, info = f"fd/{fd}", os.fstat(fd)
        os.chdir("/")
    else:
        entry, info = "cwd", os.stat(".")
    print(json.dumps([entry, info.st_dev, info.st_ino]), flush=True)
    sys.stdin.read()
finally:
    if fd is not None:
        os.chdir(base)
        for _ in range(depth):
            os.chdir(name)
        os.close(fd)
        os.unlink("held")
    for _ in range(depth):
        os.chdir("..")
        os.rmdir(name)
"""


@dataclasses.dataclass(frozen=True, slots=True)
class _Holder:
    """A child process and what it holds."""

    pid: int
    entry: str
    identity: tuple[int, int]


@contextlib.contextmanager
def _holding(base: Path, kind: str) -> cabc.Generator[_Holder]:
    """Hold a directory (``cwd``) or a file (``fd``) far below ``base``."""
    child = subprocess.Popen(  # ruff: ignore[subprocess-without-shell-equals-true] - our interpreter and script
        [sys.executable, "-c", _HOLDER, str(base), kind],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdin is not None, "the holder needs a pipe to end it"
        assert child.stdout is not None, "the holder reports through a pipe"
        entry, device, inode = json.loads(child.stdout.readline())
        with pytest.raises(OSError, match="File name too long"):
            Path(f"/proc/{child.pid}/{entry}").readlink()
        yield _Holder(child.pid, entry, (device, inode))
    finally:
        child.communicate(timeout=30)
    assert child.returncode == 0, "the holder must remove what it made"


def _table(directory: Path, pid: int) -> Path:
    """Make a process table listing this process's mounts and one other PID."""
    procfs = directory / f"proc-{pid}"
    procfs.mkdir()
    (procfs / "self").symlink_to("/proc/self")
    (procfs / str(pid)).symlink_to(f"/proc/{pid}")
    return procfs


def _identity(path: Path) -> tuple[int, int]:
    """Return the device and inode a scan records for ``path``."""
    info = path.lstat()
    return info.st_dev, info.st_ino


def _notes(
    root: Path,
    identities: set[tuple[int, int]],
    holder: _Holder,
    reviewed: tuple[int, ...] = (),
) -> list[Blocker]:
    """Report the blockers the holder alone raises against ``root``."""
    procfs = _table(Path(tempfile.mkdtemp(dir=root.parent)), holder.pid)
    scope = processes.Scope(os.getuid(), reviewed)
    return list(processes.users(root, identities, procfs, scope))


@pytest.fixture
def task(tmp_path: Path) -> Path:
    """Return a task directory."""
    directory = tmp_path / "task"
    directory.mkdir()
    return directory


@pytest.fixture
def other_filesystem(tmp_path: Path) -> cabc.Iterator[Path]:
    """Return a directory on a different device from the task's."""
    shm = Path("/dev/shm")  # ruff: ignore[hardcoded-temp-file] - the point is another filesystem
    if not shm.is_dir() or shm.stat().st_dev == tmp_path.stat().st_dev:
        pytest.skip("no second filesystem in shared memory here")
    with tempfile.TemporaryDirectory(dir=shm) as directory:
        yield Path(directory)


@pytest.mark.parametrize("kind", ["cwd", "fd"])
def test_holding_a_scanned_entry_blocks(task: Path, kind: str) -> None:
    """Identity finds a user of the task that no path can name."""
    with _holding(task, kind) as holder:
        identities = {_identity(task), holder.identity}
        for reviewed in ((), (holder.pid,)):
            assert _notes(task, identities, holder, reviewed) == [
                Blocker(BlockerKind.PROCESS, str(holder.pid))
            ], "a user of the task blocks, reviewed or not"


@pytest.mark.parametrize("kind", ["cwd", "fd"])
@pytest.mark.parametrize("place", ["unscanned in the task", "beside the task"])
def test_an_undecided_path_on_the_tasks_device_is_a_gap(
    task: Path, kind: str, place: str
) -> None:
    """Neither a match nor proof of absence leaves the PID to be reviewed."""
    base = task if place == "unscanned in the task" else task.parent
    with _holding(base, kind) as holder:
        identities = {_identity(task)}
        assert _notes(task, identities, holder) == [
            Blocker(BlockerKind.INCOMPLETE, str(holder.pid))
        ], f"a path {place} cannot be decided"
        assert not _notes(task, identities, holder, (holder.pid,)), (
            "a reviewed gap must not block"
        )


@pytest.mark.parametrize("kind", ["cwd", "fd"])
def test_another_filesystem_is_ignored(
    task: Path, other_filesystem: Path, kind: str
) -> None:
    """A device the task does not contain proves the path is outside it."""
    with _holding(other_filesystem, kind) as holder:
        assert not _notes(task, {_identity(task)}, holder), "unrelated process"


def test_a_mount_in_the_task_is_refused_without_the_process_scan(
    tmp_path: Path, task: Path, other_filesystem: Path
) -> None:
    """The scan misses a mounted device, so the mount itself must refuse."""
    (task / "nested").mkdir()
    with _holding(other_filesystem, "fd") as holder:
        procfs = tmp_path / "proc"
        (procfs / "self/fd").mkdir(parents=True)
        (procfs / "self/mountinfo").write_text(f"1 2 0:1 / {task}/nested rw - x y rw\n")
        (procfs / str(holder.pid)).symlink_to(f"/proc/{holder.pid}")
        report = inspect_source(task, procfs=procfs, scope=processes.Scope(os.getuid()))

    assert report.hazards == [Blocker(BlockerKind.UNSAFE, "nested")], (
        "the mount must block even though the holder is judged outside"
    )


def test_nothing_scanned_proves_nothing(task: Path, other_filesystem: Path) -> None:
    """Without scanned devices no device can be shown to be absent."""
    with _holding(other_filesystem, "cwd") as holder:
        assert _notes(task, set(), holder) == [
            Blocker(BlockerKind.INCOMPLETE, str(holder.pid))
        ], "an empty scan leaves the PID undecided"


def test_other_readlink_errors_are_not_swallowed(tmp_path: Path) -> None:
    """Only a path too long to spell is decided by identity."""
    proc = tmp_path / "321"
    (proc / "fd").mkdir(parents=True)
    (tmp_path / "self").symlink_to(proc)

    class FailingPath(Path):
        """Fail every link read in this synthetic table."""

        @typ.override
        def readlink(self) -> typ.Self:
            """Fail as a broken filesystem would."""
            raise OSError(errno.EIO, "Input/output error")

    table = FailingPath(tmp_path)
    with pytest.raises(OSError, match="Input/output error"):
        list(
            processes.users(
                tmp_path / "task", set(), table, processes.Scope(os.getuid())
            )
        )


def _scratch(procfs: Path, checkout: Path, *tokens: str) -> None:
    """Run one ``git scratch`` command against a chosen process table."""
    inputs = Inputs(dt.datetime.now(dt.UTC), procfs, "session", os.getuid())
    main(list(tokens), inputs=inputs, locate=lambda: checkout)


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """Return a checkout path whose sidecar holds one experiment."""
    path = tmp_path / "repo"
    path.mkdir()
    procfs = tmp_path / "empty-proc"
    (procfs / "self/fd").mkdir(parents=True)
    _scratch(procfs, path, "create", "experiments", "probe", "--purpose", "p")
    return path


_PROMOTE = ("update", "experiments", "probe", "--to", "evidence")


def test_promotion_ignores_a_long_path_on_another_filesystem(
    tmp_path: Path,
    checkout: Path,
    other_filesystem: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An unrelated process changes neither the preview nor the promotion."""
    clean = ("clean", "experiments", "probe")
    with _holding(other_filesystem, "fd") as holder:
        procfs = _table(tmp_path, holder.pid)
        capsys.readouterr()
        _scratch(procfs, checkout, *clean)
        preview = json.loads(capsys.readouterr().out)
        _scratch(procfs, checkout, *_PROMOTE)

    assert preview["blockers"] == ["unexpired"], "the holder must not be reported"
    promoted = Path(f"{checkout}.scratch") / "evidence" / "probe"
    assert promoted.is_dir(), "the task must have been promoted"


def test_promotion_accepts_a_review_of_an_undecided_long_path(
    tmp_path: Path, checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The refusal names the PID, and reviewing it lets the command go on."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    promoted = Path(f"{checkout}.scratch") / "evidence" / "probe"
    with _holding(elsewhere, "cwd") as holder:
        procfs = _table(tmp_path, holder.pid)
        with pytest.raises(SystemExit):
            _scratch(procfs, checkout, *_PROMOTE)
        refusal = json.loads(capsys.readouterr().err)
        assert refusal == {
            "error": f"Process inspection incomplete for PID {holder.pid}",
            "error_kind": "refusal",
        }, "the undecided process must be named for review"
        assert not promoted.exists(), "a refused promotion must not move the task"
        _scratch(procfs, checkout, *_PROMOTE, "--reviewed-pid", str(holder.pid))

    assert promoted.is_dir(), "the reviewed gap must let the promotion through"
