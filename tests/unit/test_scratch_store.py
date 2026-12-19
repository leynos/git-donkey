"""Check scratch store transactions in disposable sidecars.

A fixed clock and an injected inspection result isolate storage decisions.
Real files and directory locks exercise promotion, rollback and exclusion.
"""

import contextlib
import dataclasses
import datetime as dt
import fcntl
import os
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from git_donkey import scratch_store as store
from git_donkey.scratch_inspect import Inspection
from git_donkey.scratch_policy import Blocker, BlockerKind, Category, Metadata
from git_donkey.scratch_token import confirmation

_NOW = dt.datetime(2026, 12, 19, tzinfo=dt.UTC)
_RUNTIME = store.Runtime(_NOW, "session", lambda _: Inspection())
_DETAILS = Metadata(purpose="review")


@pytest.fixture
def task(tmp_path: Path) -> store.Task:
    """Return a prospective task rooted in a private directory."""
    return store.Task(tmp_path / "sidecar", Category.ACTIVE, "review", _RUNTIME)


def test_lifetime(task: store.Task) -> None:
    """Apply the injected owner and time only to new records."""
    task.create(_DETAILS, task.root.parent)
    data = task.read()
    assert data["owner"] == _RUNTIME.owner, "Use the supplied owner"
    assert dt.datetime.fromisoformat(data["created_at"]) == _NOW, "Use supplied time"
    with pytest.raises(ValueError, match="negative"):
        task.update(Metadata(hours=-1), None)
    assert task.read() == data, "Invalid edits cannot affect the stored version"


@pytest.mark.parametrize("name", ["..", "/escape"])
def test_invalid_path(task: store.Task, name: str) -> None:
    """Reject names that could escape the category."""
    with pytest.raises(ValueError, match="task"):
        dataclasses.replace(task, name=name)


def test_redirected_category(task: store.Task) -> None:
    """A linked category cannot redirect storage outside the root."""
    task.root.mkdir()
    (task.root / task.category.value).symlink_to(task.root.parent)
    with pytest.raises(ValueError, match="redirected"):
        task.resolve_path()


@pytest.mark.parametrize("relative", ["scratch.toml", "sidecar/child", "project", "."])
def test_reject_unsafe_source(task: store.Task, relative: str) -> None:
    """A direct create call protects the checkout, sidecar and manifests."""
    base = task.root.parent
    source = base / relative
    source.mkdir(parents=True, exist_ok=True)
    with pytest.raises(ValueError, match=r"checkout|sidecar|manifest"):
        task.create(_DETAILS, base / "project/src", source)
    assert source.exists(), "Forbidden sources must stay in place"


def test_migration_blockers(task: store.Task) -> None:
    """Only standalone Git warnings permit moving a tree intact."""
    source = task.root.parent / "clone"
    source.mkdir()
    result = Inspection(
        publication=[Blocker(BlockerKind.PUBLICATION)],
        hazards=[Blocker(BlockerKind.PROCESS, "123")],
    )
    runtime = dataclasses.replace(_RUNTIME, inspect=lambda _: result)
    candidate = dataclasses.replace(task, runtime=runtime)
    with pytest.raises(ValueError, match="Process 123 uses"):
        candidate.create(_DETAILS, task.root.parent / "checkout", source)
    result.hazards.pop()
    candidate.create(_DETAILS, task.root.parent / "checkout", source)
    assert (task.resolve_path() / source.name).is_dir(), "Move intact Git data"


def test_failed_promotion(task: store.Task) -> None:
    """A failed installation restores the original directory and manifest."""
    task.create(_DETAILS, task.root.parent)
    original = task.read()

    def fail(_path: Path, _data: object) -> None:
        """Simulate a failed installation."""
        msg = "installation failed"
        raise OSError(msg)

    task = dataclasses.replace(task, io=dataclasses.replace(task.io, replace=fail))
    with pytest.raises(OSError, match="installation failed"):
        task.update(_DETAILS, Category.EVIDENCE)
    assert task.read() == original, "The original item must remain readable"


def test_update_lock(task: store.Task) -> None:
    """A competing writer cannot lock the root during read or installation."""
    task.create(_DETAILS, task.root.parent)
    original = task.io
    stages = []

    def check_exclusion() -> None:
        """Probe an independent lock description without blocking."""
        with contextlib.ExitStack() as stack:
            fd = os.open(task.root, os.O_RDONLY)
            stack.callback(os.close, fd)
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def read(path: Path, category: Category) -> store.Manifest:
        """Check exclusion when taking the snapshot."""
        check_exclusion()
        stages.append("read")
        return original.read(path, category)

    def replace(path: Path, data: store.Manifest) -> None:
        """Check exclusion after the rename."""
        check_exclusion()
        stages.append("replace")
        original.replace(path, data)

    task = dataclasses.replace(task, io=store.ManifestIO(read, replace))
    task.update(_DETAILS, Category.EVIDENCE)
    assert stages == ["read", "replace"], "Check both transaction boundaries"


@settings(deadline=None)
@given(st.lists(st.sampled_from(list(Category)), min_size=1, max_size=8))
def test_retention_sequences(destinations: list[Category]) -> None:
    """An arbitrary sequence of updates cannot downgrade recovery data."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        item = store.Task(root, Category.ACTIVE, "item", _RUNTIME)
        item.create(_DETAILS, root.parent)
        for target in destinations:
            edits = Metadata(reproducible=True, verification="checked")
            if item.category is Category.RECOVERY and target is not Category.RECOVERY:
                with pytest.raises(ValueError, match="downgrade"):
                    item.update(edits, target)
            else:
                item.update(edits, target)
                item = dataclasses.replace(item, category=target)
            assert item.read()["retention"] == item.category.retention, (
                "Retained manifest and task category must agree"
            )


@settings(deadline=None)
@given(
    st.lists(
        st.tuples(st.booleans(), st.integers(min_value=0, max_value=96)),
        min_size=1,
        max_size=6,
    )
)
def test_provenance_edits(edits: list[tuple[bool, int]]) -> None:
    """Independent partial edits preserve unrelated provenance and deadlines."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        item = store.Task(root, Category.ACTIVE, "item", _RUNTIME)
        item.create(
            Metadata(purpose="test", capture="backup", hours=0, source_ref="main"),
            root.parent,
        )
        ref, expiry = "main", _NOW
        for change_ref, number in edits:
            if change_ref:
                ref = f"branch-{number}"
                edit = Metadata(source_ref=ref)
            else:
                expiry = _NOW + dt.timedelta(hours=number)
                edit = Metadata(hours=number)
            item.update(edit, None)
            data = item.read()
            assert data.get("provenance") == {"capture": "backup", "source_ref": ref}, (
                "Merge provenance"
            )
            assert data.get("expires_at") == expiry.isoformat(), "Renew only on request"


def test_confirmation_identity(task: store.Task) -> None:
    """A matching digest alone cannot authorize a different sidecar."""
    twin = dataclasses.replace(task, root=task.root.parent / "another")
    assert task.identifier == twin.identifier, "Both have the same logical name"
    assert confirmation(task.resolve_path(), "same") != confirmation(
        twin.resolve_path(), "same"
    ), "Bind location"
    assert confirmation(task.resolve_path(), "before") != confirmation(
        task.resolve_path(), "after"
    ), "Bind content"


def test_metadata_only_gap(task: store.Task) -> None:
    """An incomplete activity check blocks edits as well as relocation."""
    task.create(_DETAILS, task.root.parent)
    original = task.read()
    runtime = dataclasses.replace(
        _RUNTIME,
        inspect=lambda _: Inspection(hazards=[Blocker(BlockerKind.INCOMPLETE, "123")]),
    )
    with pytest.raises(ValueError, match="incomplete for PID 123"):
        dataclasses.replace(task, runtime=runtime).update(
            Metadata(purpose="changed"), None
        )
    assert task.read() == original, "Refusal must preserve the manifest"
