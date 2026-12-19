"""Check the scratch review boundary with an injected clock and real files.

The inspection double controls activity and the moment a writer changes a
task. The removal adapter must leave unreviewed content intact.
"""

import dataclasses
import datetime as dt
import hashlib
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from git_donkey.scratch_inspect import Inspection
from git_donkey.scratch_policy import Category
from git_donkey.scratch_remove import withdraw
from git_donkey.scratch_review import Inventory, Review
from git_donkey.scratch_store import Metadata, Runtime, Task, locked

_NOW = dt.datetime(2026, 12, 19, tzinfo=dt.UTC)


def _observe(path: Path) -> Inspection:
    """Fingerprint a small fixture without relying on process timing."""
    digest = hashlib.sha256()
    entries = {}
    for child in (path, *sorted(path.rglob("*"))):
        info = child.stat()
        entries[child] = (info.st_dev, info.st_ino)
        if child.is_file():
            digest.update(child.read_bytes())
    return Inspection(entries=entries, digest=digest.hexdigest())


def _task(root: Path, category: Category = Category.EXPERIMENTS) -> Task:
    """Create an immediately reviewable resource with a known owner."""
    task = Task(root, category, "demo", Runtime(_NOW, "test", _observe))
    task.create(Metadata(purpose="test", hours=0, verification="verified"), root.parent)
    return task


@pytest.fixture
def review() -> Review:
    """Use production inventory, locking and withdrawal."""
    return Review(Inventory.scan, locked, withdraw)


def test_scan_and_preview_preserve_loose_items(tmp_path: Path, review: Review) -> None:
    """Unclassified items block review without altering the inventory."""
    task = _task(tmp_path)
    (tmp_path / "README.md").touch()
    (tmp_path / "unknown").mkdir()
    (tmp_path / "alias").symlink_to(tmp_path / "unknown")
    (tmp_path / "active/broken").mkdir(parents=True)
    before = _observe(tmp_path)
    inventory = Inventory.scan(tmp_path, task.runtime)
    assert set(inventory.unclassified) == {
        str(tmp_path / name) for name in ("unknown", "alias", "active/broken")
    }, "Reject redirected, unknown and malformed items"
    assert review.preview(task)["token"] is None, "Unknown neighbours block approval"
    assert before == _observe(tmp_path), "Inventory and preview must be read-only"


def test_recovery_receipt(tmp_path: Path, review: Review) -> None:
    """A matching digest alone cannot release recovery data."""
    task = _task(tmp_path, Category.RECOVERY)
    other = _task(tmp_path)
    token = str(review.preview(task)["token"])
    with pytest.raises(ValueError, match="authorize-recovery"):
        review.remove(task, token, authorize_recovery=False)
    receipt = review.remove(task, token, authorize_recovery=True)
    assert not task.resolve_path().exists(), "Remove exactly the authorized task"
    assert str(other.resolve_path()) in str(receipt["retained"]), (
        "Report retained tasks"
    )


def test_late_write_survives(tmp_path: Path, review: Review) -> None:
    """Insert a file after confirmation inspection and before withdrawal."""
    task = _task(tmp_path)
    token = str(review.preview(task)["token"])

    def race(path: Path) -> Inspection:
        """Simulate a writer just after the last inspection in place."""
        result = _observe(path)
        if path == task.resolve_path():
            (path / "late").write_bytes(b"valuable")
        return result

    candidate = dataclasses.replace(task, runtime=Runtime(_NOW, "test", race))
    with pytest.raises(ValueError, match="changed"):
        review.remove(candidate, token, authorize_recovery=False)
    assert (task.resolve_path() / "late").exists(), "Restore unreviewed data"


@settings(max_examples=12)
@given(payloads=st.lists(st.binary(min_size=1), min_size=1, max_size=5))
def test_retirement_requires_current_token(payloads: list[bytes]) -> None:
    """Every mutation invalidates the previous review, including same-size edits."""
    service = Review(Inventory.scan, locked, withdraw)
    with tempfile.TemporaryDirectory() as directory:
        task = _task(Path(directory))
        for index, content in enumerate(payloads):
            stale = str(service.preview(task)["token"])
            (task.resolve_path() / "data").write_bytes(bytes([index]) + content)
            with pytest.raises(ValueError, match="changed"):
                service.remove(task, stale, authorize_recovery=False)
        valid = str(service.preview(task)["token"])
        service.remove(task, valid, authorize_recovery=False)
        assert not task.resolve_path().exists(), "The latest token should succeed"
