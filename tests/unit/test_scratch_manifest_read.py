"""Check that a manifest is judged by the file actually opened.

A writer that does not take the sidecar lock can swap ``scratch.toml`` after
its path was checked. The reader must refuse what it then opens, without
following a link or waiting on a FIFO.
"""

import datetime as dt
import functools
import os
import signal
import socket
import typing as typ
from pathlib import Path

import pytest

from git_donkey import scratch_persistence as persistence
from git_donkey import scratch_transactions as store
from git_donkey.scratch_policy import Category, Metadata
from git_donkey.scratch_runtime import Runtime
from git_donkey.scratch_store import Task

_NOW = dt.datetime(2026, 12, 19, tzinfo=dt.UTC)


@pytest.fixture
def task(tmp_path: Path) -> Task:
    """Return a created task that is never inspected."""
    created = Task(
        tmp_path / "sidecar",
        Category.EXPERIMENTS,
        "race",
        Runtime(_NOW, "session", lambda _: pytest.fail("inspected the task")),
    )
    store.create(created, Metadata(purpose="review"), tmp_path)
    return created


def _swap(manifest: Path, shape: str) -> None:
    """Replace the checked manifest with something else."""
    outside = manifest.rename(manifest.parents[3] / "external.toml")
    match shape:
        case "link":
            manifest.symlink_to(outside)
        case "fifo":
            os.mkfifo(manifest)
        case "directory":
            manifest.mkdir()
        case "socket":
            with socket.socket(socket.AF_UNIX) as server:
                os.chdir(manifest.parent)
                server.bind(manifest.name)
        case _:
            assert shape == "missing", shape


@pytest.fixture
def deadline() -> typ.Iterator[None]:
    """Fail instead of hanging if an open waits for a FIFO writer."""

    def expired(*_args: object) -> typ.Never:
        """Interrupt the blocked call."""
        msg = "Opening the manifest blocked"
        raise TimeoutError(msg)

    previous = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, 5)
    yield
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, previous)


@pytest.mark.usefixtures("deadline")
@pytest.mark.parametrize("shape", ["link", "fifo", "directory", "socket", "missing"])
@pytest.mark.parametrize("operation", ["read", "update"])
def test_a_manifest_swapped_after_its_check_is_refused(
    task: Task, monkeypatch: pytest.MonkeyPatch, shape: str, operation: str
) -> None:
    """Nothing but the regular file in the task directory is ever parsed."""
    monkeypatch.chdir(task.root.parent)
    real_direct = persistence._direct
    real_is_file = Path.is_file
    swapped: list[Path] = []

    def direct(path: Path) -> None:
        """Pass the real check, then let another writer win the race."""
        real_direct(path)
        if path.name == "scratch.toml" and not swapped:
            swapped.append(path)
            _swap(task.verify_path() / path.name, shape)

    def is_file(path: Path, **kwargs: bool) -> bool:
        """Answer as the earlier check would have, before the swap."""
        return path.name == "scratch.toml" or real_is_file(path, **kwargs)

    monkeypatch.setattr(persistence, "_direct", direct)
    monkeypatch.setattr(Path, "is_file", is_file)

    act = (
        task.read
        if operation == "read"
        else functools.partial(store.update, task, Metadata(purpose="changed"), None)
    )
    with pytest.raises(ValueError, match=r"redirected path|regular manifest"):
        act()

    assert swapped, "The substitution must have happened"


def test_an_update_reads_through_the_held_directory(
    task: Task, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Replacing the task directory cannot change which manifest is read."""
    real_direct = persistence._direct

    def direct(path: Path) -> None:
        """Move the held directory away and leave an impostor in its place."""
        real_direct(path)
        item = path.parent
        if path.name == "scratch.toml" and not item.with_name("moved").exists():
            item.rename(item.with_name("moved"))
            item.mkdir()
            (item / path.name).write_text("not = 'a manifest'", encoding="utf-8")

    monkeypatch.setattr(persistence, "_direct", direct)

    with pytest.raises(ValueError, match="Task changed during update"):
        store.update(task, Metadata(purpose="changed"), None)
