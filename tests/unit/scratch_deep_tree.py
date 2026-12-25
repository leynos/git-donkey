"""Make, hold and remove directory trees too deep to name in one path.

Linux cannot spell a path of more than 4,095 bytes, so these helpers reach the
bottom with calls relative to a parent directory. ``holding`` keeps a child
process inside such a tree so that the parent can inspect it.
"""

import collections.abc as cabc
import contextlib
import dataclasses
import json
import os
import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import] - a child holds it
import sys
import typing as typ
from pathlib import Path

import pytest

NAME = "d" * 200
DEPTH = 4200 // (len(NAME) + 1) + 1

_HOLDER = """
import json, os, shutil, sys, time

base, kind, fault, name, depth = *sys.argv[1:5], int(sys.argv[5])
if fault == "chdir":
    real, calls = os.chdir, []
    def chdir(path):
        calls.append(path)
        if path == name and calls.count(name) == 3:
            raise OSError("injected chdir failure")
        real(path)
    os.chdir = chdir
os.chdir(base)
try:
    for _ in range(depth):
        os.mkdir(name)
        os.chdir(name)
    if kind == "fd":
        fd = os.open("held", os.O_CREAT | os.O_RDONLY, 0o600)
        entry, info = f"fd/{fd}", os.fstat(fd)
        os.chdir("/")
    else:
        entry, info = "cwd", os.stat(".")
    print(json.dumps([entry, info.st_dev, info.st_ino]), flush=True)
    sys.stdin.read()
    if fault == "hang":
        time.sleep(600)
finally:
    os.chdir(base)
    if os.path.isdir(name):
        shutil.rmtree(name)
"""


@contextlib.contextmanager
def _removing(base: Path, *, always: bool) -> cabc.Generator[None]:
    """Remove the chain after a failure, or ``always``, keeping the first error."""
    try:
        yield
    except BaseException as failure:
        try:
            remove_deep(base)
        except OSError as error:
            failure.add_note(f"the deep tree could not be removed: {error}")
        raise
    if always:
        remove_deep(base)


def _descend(base: Path) -> None:
    """Make each directory inside the last, by descriptor."""
    parent = os.open(base, os.O_RDONLY)
    try:
        for _ in range(DEPTH):
            os.mkdir(NAME, dir_fd=parent)
            child = os.open(NAME, os.O_RDONLY, dir_fd=parent)
            os.close(parent)
            parent = child
    finally:
        os.close(parent)


def make_deep(base: Path) -> None:
    """Make a chain of directories below ``base``, or leave none behind."""
    with _removing(base, always=False):
        _descend(base)


def remove_deep(base: Path) -> None:
    """Remove the chain below ``base``, if there is one.

    ``shutil.rmtree`` walks by directory descriptor, so only the short path to
    the top of the chain is ever spelt out.
    """
    if (base / NAME).is_dir():
        shutil.rmtree(base / NAME)


@dataclasses.dataclass(frozen=True, slots=True)
class Holder:
    """A child process and what it holds."""

    pid: int
    entry: str
    identity: tuple[int, int]


def _started(child: "subprocess.Popen[str]") -> Holder:
    """Wait for the child to report what it holds."""
    stdout = typ.cast("typ.IO[str]", child.stdout)
    report = stdout.readline()
    if not report:
        msg = "the holder could not make its tree"
        raise AssertionError(msg)
    entry, device, inode = json.loads(report)
    return Holder(child.pid, entry, (device, inode))


def _end(child: "subprocess.Popen[str]", timeout: float) -> None:
    """Close the child's input, and kill it if it does not then end."""
    try:
        child.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        child.kill()
        child.communicate()


@contextlib.contextmanager
def holding(
    base: Path, kind: str, *, fault: str = "", timeout: float = 30
) -> cabc.Generator[Holder]:
    """Hold a directory (``cwd``) or a file (``fd``) far below ``base``.

    ``fault`` makes the child fail on the way down (``chdir``) or never end
    (``hang``), to test that the tree is removed all the same.

    Yields
    ------
    Holder
        The child and the entry it holds.

    Raises
    ------
    AssertionError
        If the child cannot make the tree, or does not remove it itself.
    """
    command = [sys.executable, "-c", _HOLDER, str(base), kind, fault]
    child = subprocess.Popen(  # ruff: ignore[subprocess-without-shell-equals-true] - ours
        [*command, NAME, str(DEPTH)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    # The child removes its own tree; this also covers one that could not.
    with _removing(base, always=True):
        try:
            holder = _started(child)
            with pytest.raises(OSError, match="File name too long"):
                Path(f"/proc/{holder.pid}/{holder.entry}").readlink()
            yield holder
        finally:
            _end(child, timeout)
        if child.returncode != 0:
            msg = "the holder must remove what it made"
            raise AssertionError(msg)
