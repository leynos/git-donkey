"""Check that a manifest-only update leaves the task's contents unexamined.

An update that changes no category moves nothing, so it reads and replaces
``scratch.toml`` alone. Links and special files elsewhere in the task must not
refuse it, while every operation that moves or removes contents still does.
"""

import dataclasses
import datetime as dt
import operator
import os
import typing as typ
from pathlib import Path

import pytest

from git_donkey import scratch_transactions as store
from git_donkey.scratch_inspect import Inspection, inspect_source
from git_donkey.scratch_move import MoveRefusedError
from git_donkey.scratch_policy import Category, Metadata
from git_donkey.scratch_process import Scope
from git_donkey.scratch_runtime import Runtime
from git_donkey.scratch_store import Task

_NOW = dt.datetime(2026, 12, 19, tzinfo=dt.UTC)
_DETAILS = Metadata(purpose="review", reproducible=True)


def _never(*_args: object) -> typ.Never:
    """Stand in for an inspector that a manifest-only update must not call."""
    msg = "A manifest-only update inspected the task"
    raise AssertionError(msg)


@pytest.fixture
def task(tmp_path: Path) -> Task:
    """Return a created task whose runtime refuses to inspect anything."""
    procfs = tmp_path / "proc"
    (procfs / "self/fd").mkdir(parents=True)
    (procfs / "self/mountinfo").touch()
    created = Task(
        tmp_path / "sidecar",
        Category.EXPERIMENTS,
        "review",
        Runtime(_NOW, "session", _never, inspect_open=_never),
    )
    store.create(created, _DETAILS, tmp_path)
    return created


def _inspecting(task: Task) -> Task:
    """Give the task the real inspector for operations that move contents."""

    def inspect(path: Path) -> Inspection:
        """Walk the real tree against an empty process table."""
        procfs = task.root.parent / "proc"
        return inspect_source(path, procfs=procfs, scope=Scope(os.getuid()))

    runtime = dataclasses.replace(task.runtime, inspect=inspect, inspect_open=None)
    return dataclasses.replace(task, runtime=runtime)


def _link(path: Path, shape: str) -> None:
    """Add one kind of entry that cleanup and migration refuse."""
    match shape:
        case "inside":
            (path / "a").write_text("kept", encoding="utf-8")
            (path / "b").symlink_to("a")
        case "outside":
            (path / "b").symlink_to(path.parents[2])
        case "dangling":
            (path / "b").symlink_to("absent")
        case _:
            os.mkfifo(path / "b")


_SHAPES = ("inside", "outside", "dangling", "fifo")


@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize(
    "change",
    [
        (Metadata(purpose="changed"), "purpose", "changed"),
        (Metadata(owner="other"), "owner", "other"),
        (Metadata(hours=72), "expires_at", "2026-12-22T00:00:00+00:00"),
        (Metadata(reproducible=False), "reproducible", False),
        (Metadata(verification="checksum"), "verification", "checksum"),
        (Metadata(capture="copied"), "capture", "copied"),
        (Metadata(source_ref="main"), "source_ref", "main"),
        (Metadata(source_commit="abc123"), "source_commit", "abc123"),
        (Metadata(issue=228), "related_issues", [228]),
        (Metadata(pr=42), "related_pull_requests", [42]),
    ],
    ids=operator.itemgetter(1),
)
def test_every_field_updates_beside_unsafe_entries(
    task: Task, shape: str, change: tuple[Metadata, str, object]
) -> None:
    """Each metadata edit succeeds without the inspector being called."""
    edit, field, expected = change
    _link(task.verify_path(), shape)

    data = store.update(task, edit, None)

    provenance = data.get("provenance", {})
    assert {**provenance, **data}[field] == expected, "Apply the edit"
    assert task.read() == data, "Install the edited manifest"
    assert os.path.lexists(task.verify_path() / "b"), "Leave the contents alone"


def test_naming_the_current_category_moves_nothing(task: Task) -> None:
    """``--to`` the present category is still a manifest-only update."""
    _link(task.verify_path(), "outside")

    data = store.update(task, Metadata(purpose="changed"), Category.EXPERIMENTS)

    assert data["purpose"] == "changed", "Apply the edit without inspecting"


@pytest.mark.parametrize("shape", ["link", "dangling", "fifo", "directory"])
def test_a_manifest_that_is_not_a_regular_file_is_refused(
    task: Task, shape: str
) -> None:
    """The one entry an update touches must be a direct regular file."""
    manifest = task.verify_path() / "scratch.toml"
    outside = manifest.rename(task.root.parent / "external.toml")
    original = outside.read_bytes()
    match shape:
        case "link":
            manifest.symlink_to(outside)
        case "dangling":
            manifest.symlink_to("absent")
        case "fifo":
            os.mkfifo(manifest)
        case _:
            manifest.mkdir()

    with pytest.raises(ValueError, match=r"redirected path|regular manifest"):
        store.update(task, Metadata(purpose="changed"), None)

    assert outside.read_bytes() == original, "Do not write through the entry"


@pytest.mark.parametrize("shape", _SHAPES)
def test_promotion_still_refuses_unsafe_entries(task: Task, shape: str) -> None:
    """Moving to another category keeps every check."""
    _link(task.verify_path(), shape)

    with pytest.raises(MoveRefusedError):
        store.update(_inspecting(task), Metadata(), Category.EVIDENCE)

    assert task.read()["retention"] == "experiment", "Keep the task in place"


@pytest.mark.parametrize("shape", _SHAPES)
def test_migration_still_refuses_unsafe_entries(task: Task, shape: str) -> None:
    """Moving a source into a task keeps every check."""
    source = task.root.parent / "one" / "two" / "payload"
    source.mkdir(parents=True)
    _link(source, shape)
    other = dataclasses.replace(_inspecting(task), name="migrated")

    with pytest.raises(MoveRefusedError):
        store.create(other, _DETAILS, task.root.parent / "checkout", source)

    assert os.path.lexists(source / "b"), "Keep the source in place"
