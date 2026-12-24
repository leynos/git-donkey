"""Check scratch store transactions in disposable sidecars.

A fixed clock and an injected inspection result isolate storage decisions.
Real files and directory locks exercise promotion, rollback and exclusion.
"""

import collections.abc as cabc
import contextlib
import dataclasses
import datetime as dt
import fcntl
import functools
import os
import tempfile
import typing as typ
from pathlib import Path
from unittest import mock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from syrupy.assertion import SnapshotAssertion

from git_donkey import scratch_persistence as persistence
from git_donkey import scratch_transactions as store
from git_donkey.scratch_blockers import Blocker, BlockerKind
from git_donkey.scratch_inspect import Inspection
from git_donkey.scratch_inventory import scan
from git_donkey.scratch_manifest import Manifest
from git_donkey.scratch_move import MoveRefusedError
from git_donkey.scratch_persistence import ManifestIO
from git_donkey.scratch_policy import Category, Metadata
from git_donkey.scratch_render import _diagnostic
from git_donkey.scratch_review import describe
from git_donkey.scratch_runtime import Runtime, locked, validated_root
from git_donkey.scratch_store import Task
from git_donkey.scratch_token import confirmation

_NOW = dt.datetime(2026, 12, 19, tzinfo=dt.UTC)
_RUNTIME = Runtime(_NOW, "session", lambda _: Inspection())
_DETAILS = Metadata(purpose="review")


@pytest.fixture
def task(tmp_path: Path) -> Task:
    """Return a prospective task rooted in a private directory."""
    return Task(tmp_path / "sidecar", Category.ACTIVE, "review", _RUNTIME)


def test_lifetime(task: Task) -> None:
    """Apply the injected owner and time only to new records."""
    store.create(task, _DETAILS, task.root.parent)
    data = task.read()
    assert data["owner"] == _RUNTIME.owner, "Use the supplied owner"
    assert dt.datetime.fromisoformat(data["created_at"]) == _NOW, "Use supplied time"
    with pytest.raises(ValueError, match="negative"):
        store.update(task, Metadata(hours=-1), None)
    assert task.read() == data, "Invalid edits cannot affect the stored version"


@pytest.mark.parametrize("name", ["..", "/escape"])
def test_invalid_path(task: Task, name: str) -> None:
    """Reject names that could escape the category."""
    with pytest.raises(ValueError, match="task"):
        dataclasses.replace(task, name=name)


def test_redirected_category(task: Task) -> None:
    """A linked category cannot redirect storage outside the root."""
    task.root.mkdir()
    (task.root / task.category.value).symlink_to(task.root.parent)
    with pytest.raises(ValueError, match="redirected"):
        task.verify_path()


@pytest.mark.parametrize("relative", ["scratch.toml", "sidecar/child", "project", "."])
def test_reject_unsafe_source(task: Task, relative: str) -> None:
    """A direct create call protects the checkout, sidecar and manifests."""
    base = task.root.parent
    source = base / relative
    source.mkdir(parents=True, exist_ok=True)
    with pytest.raises(ValueError, match=r"checkout|sidecar|manifest"):
        store.create(task, _DETAILS, base / "project/src", source)
    assert source.exists(), "Forbidden sources must stay in place"


def test_migration_blockers(task: Task) -> None:
    """Only standalone Git warnings permit moving a tree intact."""
    source = task.root.parent / "clone"
    source.mkdir()
    result = Inspection(
        publication=[Blocker(BlockerKind.PUBLICATION)],
        hazards=[Blocker(BlockerKind.PROCESS, "123")],
    )
    runtime = dataclasses.replace(_RUNTIME, inspect=lambda _: result)
    candidate = dataclasses.replace(task, runtime=runtime)
    with pytest.raises(MoveRefusedError) as failure:
        store.create(candidate, _DETAILS, task.root.parent / "checkout", source)
    assert failure.value.reasons == result.hazards, "Retain the typed observation"
    result.hazards.pop()
    store.create(candidate, _DETAILS, task.root.parent / "checkout", source)
    assert (task.verify_path() / source.name).is_dir(), "Move intact Git data"


def test_failed_promotion(task: Task) -> None:
    """A failed installation restores the original directory and manifest."""
    store.create(task, _DETAILS, task.root.parent)
    original = task.read()

    def fail(_path: Path, _data: object) -> None:
        """Simulate a failed installation."""
        msg = "installation failed"
        raise OSError(msg)

    task = dataclasses.replace(task, io=dataclasses.replace(task.io, replace=fail))
    with pytest.raises(OSError, match="installation failed"):
        store.update(task, _DETAILS, Category.EVIDENCE)
    assert task.read() == original, "The original item must remain readable"


def _check_exclusion(root: Path) -> None:
    """Probe an independent lock description without blocking."""
    with contextlib.ExitStack() as stack:
        fd = os.open(root, os.O_RDONLY)
        stack.callback(os.close, fd)
        with pytest.raises(BlockingIOError):
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_update_lock(task: Task) -> None:
    """A competing writer cannot lock the root during read or installation."""
    store.create(task, _DETAILS, task.root.parent)
    original = task.io
    stages = []

    def read(path: Path, category: Category, directory: int | None = None) -> Manifest:
        """Check exclusion when taking the snapshot."""
        _check_exclusion(task.root)
        stages.append("read")
        return original.read(path, category, directory)

    def replace(path: Path, data: Manifest) -> None:
        """Check exclusion after the rename."""
        _check_exclusion(task.root)
        stages.append("replace")
        original.replace(path, data)

    task = dataclasses.replace(task, io=ManifestIO(read, replace))
    store.update(task, _DETAILS, Category.EVIDENCE)
    assert stages == ["read", "replace"], "Check both transaction boundaries"


@settings(deadline=None)
@given(st.lists(st.sampled_from(list(Category)), min_size=1, max_size=8))
def test_retention_sequences(destinations: list[Category]) -> None:
    """An arbitrary sequence of updates cannot downgrade recovery data."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        item = Task(root, Category.ACTIVE, "item", _RUNTIME)
        store.create(item, _DETAILS, root.parent)
        for target in destinations:
            edits = Metadata(reproducible=True, verification="checked")
            if item.category is Category.RECOVERY and target is not Category.RECOVERY:
                with pytest.raises(ValueError, match="downgrade"):
                    store.update(item, edits, target)
            else:
                store.update(item, edits, target)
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
        item = Task(root, Category.ACTIVE, "item", _RUNTIME)
        store.create(
            item,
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
            store.update(item, edit, None)
            data = item.read()
            assert data.get("provenance") == {"capture": "backup", "source_ref": ref}, (
                "Merge provenance"
            )
            assert data.get("expires_at") == expiry.isoformat(), "Renew only on request"


def test_confirmation_identity(task: Task) -> None:
    """A matching digest alone cannot authorize a different sidecar."""
    twin = dataclasses.replace(task, root=task.root.parent / "another")
    assert task.identifier == twin.identifier, "Both have the same logical name"
    assert confirmation(task.verify_path(), "same") != confirmation(
        twin.verify_path(), "same"
    ), "Bind location"
    assert confirmation(task.verify_path(), "before") != confirmation(
        task.verify_path(), "after"
    ), "Bind content"


def test_metadata_only_gap(task: Task) -> None:
    """An incomplete activity check blocks relocation but not an edit."""
    store.create(task, _DETAILS, task.root.parent)
    runtime = dataclasses.replace(
        _RUNTIME,
        inspect=lambda _: Inspection(hazards=[Blocker(BlockerKind.INCOMPLETE, "123")]),
    )
    candidate = dataclasses.replace(task, runtime=runtime)

    store.update(candidate, Metadata(purpose="changed"), None)
    with pytest.raises(MoveRefusedError) as failure:
        store.update(candidate, Metadata(), Category.EVIDENCE)

    assert task.read()["purpose"] == "changed", "Edit without a process check"
    assert failure.value.reasons == [Blocker(BlockerKind.INCOMPLETE, "123")], (
        "Preserve the PID"
    )


def test_write_ports(task: Task) -> None:
    """Migration and promotion rename under the supplied lock. Scan only reads."""
    locks: list[Path] = []
    moves: list[tuple[Path, Path]] = []

    @contextlib.contextmanager
    def lock(root: Path) -> cabc.Generator[int]:
        """Record the scope of each transaction."""
        locks.append(root)
        with locked(root) as fd:
            yield fd

    def rename(source: Path, target: Path) -> None:
        """Observe each move before delegating to the filesystem."""
        _check_exclusion(task.root)
        moves.append((source.resolve(), target.resolve()))
        source.rename(target)

    runtime = dataclasses.replace(task.runtime, lock=lock, rename=rename)
    task = dataclasses.replace(task, runtime=runtime)
    payload = task.root.parent / "payload"
    payload.touch()
    store.create(task, _DETAILS, task.root.parent / "repo", payload)
    store.update(task, _DETAILS, Category.EVIDENCE)
    destination = dataclasses.replace(task, category=Category.EVIDENCE).verify_path()
    before = (destination / "scratch.toml").stat()
    scan(task.root, _NOW, functools.partial(Task, runtime=runtime))
    assert (destination / "scratch.toml").stat().st_mtime_ns == before.st_mtime_ns, (
        "Scan preserves the manifest"
    )
    assert locks == [task.root, task.root], "Lock only the two writes"
    assert moves == [
        (payload, task.verify_path() / payload.name),
        (task.verify_path(), destination),
    ], "Move only the migration source and promoted directory"


def test_initial_manifest_port(task: Task) -> None:
    """Only the exclusive installation port receives a new manifest."""
    writes: list[Path] = []

    def install(path: Path, data: Manifest) -> None:
        """Record the directory and persist the supplied manifest."""
        writes.append(path.resolve())
        task.io.install(path, data)

    candidate = dataclasses.replace(
        task, io=dataclasses.replace(task.io, install=install)
    )
    created = store.create(candidate, _DETAILS, task.root.parent)
    assert writes == [candidate.verify_path()], "Install once in the new directory"
    assert candidate.read() == created, "Persist the reported manifest"


def test_exclusive_install_collision(task: Task) -> None:
    """A competing manifest is never overwritten or removed during rollback."""

    def compete(path: Path, data: Manifest) -> None:
        """Create a file between directory creation and exclusive installation."""
        (path / "scratch.toml").write_text("competing writer")
        task.io.install(path, data)

    candidate = dataclasses.replace(
        task, io=dataclasses.replace(task.io, install=compete)
    )
    with pytest.raises(FileExistsError):
        store.create(candidate, _DETAILS, task.root.parent)
    assert (task.verify_path() / "scratch.toml").read_text() == "competing writer", (
        "Preserve the other writer's file"
    )


def test_failed_migration(task: Task) -> None:
    """An unavailable rename leaves only the original source."""

    def refuse(_source: Path, _destination: Path) -> None:
        """Refuse the move after the manifest has been installed."""
        raise PermissionError

    source = task.root.parent / "payload"
    source.touch()
    candidate = dataclasses.replace(
        task, runtime=dataclasses.replace(task.runtime, rename=refuse)
    )
    with pytest.raises(PermissionError):
        store.create(candidate, _DETAILS, task.root.parent / "repo", source)
    assert source.exists(), "Keep the original payload"
    assert not task.verify_path().exists(), "Remove the incomplete task"


def test_redirected_manifest(task: Task) -> None:
    """Reject an external manifest even when its contents are valid."""
    store.create(task, _DETAILS, task.root.parent)
    manifest = task.verify_path() / "scratch.toml"
    outside = manifest.rename(task.root.parent / "external.toml")
    manifest.symlink_to(outside)
    with pytest.raises(ValueError, match="Refusing redirected path"):
        task.read()
    inventory = scan(task.root, _NOW, functools.partial(Task, runtime=task.runtime))
    assert not inventory.tasks, "Do not classify the redirected manifest"
    assert inventory.unclassified == [task.identifier], "Surface the unclassified item"
    with pytest.raises(ValueError, match="Refusing redirected path"):
        store.update(task, _DETAILS, None)
    assert manifest.is_symlink(), "Do not replace an external reference"


def _fail_encoding(_data: Manifest) -> typ.Never:
    """Fail after opening the new file to exercise real staging cleanup."""
    msg = "write failed"
    raise OSError(msg)


def test_failed_replacement_cleanup(task: Task) -> None:
    """A failed write preserves the original and discards the temporary file."""
    store.create(task, _DETAILS, task.root.parent)
    path = task.verify_path()
    manifest = path / "scratch.toml"
    before = manifest.read_bytes()
    io = dataclasses.replace(
        task.io, replace=functools.partial(persistence._replace, encode=_fail_encoding)
    )
    task = dataclasses.replace(task, io=io)
    with pytest.raises(OSError, match="write failed"):
        store.update(task, Metadata(purpose="changed"), None)
    assert manifest.read_bytes() == before, "Preserve the previous version"
    assert list(path.iterdir()) == [manifest], "Remove all staging files"


def test_failed_exclusive_cleanup(task: Task) -> None:
    """Exclusive creation must remove its own incomplete manifest after failure."""
    io = dataclasses.replace(
        task.io,
        install=functools.partial(persistence._exclusive, encode=_fail_encoding),
    )
    task = dataclasses.replace(task, io=io)
    with pytest.raises(OSError, match="write failed"):
        store.create(task, _DETAILS, task.root.parent)
    assert not task.verify_path().exists(), "Remove the partial manifest and directory"


@pytest.mark.parametrize("dangling", [True, False])
def test_parent_after_link(tmp_path: Path, *, dangling: bool) -> None:
    """Normalizing parent components must never hide a redirected ancestor."""
    link = tmp_path / "alias"
    link.symlink_to(tmp_path / "missing" if dangling else tmp_path)
    with pytest.raises(ValueError, match="Refusing redirected path"):
        validated_root(link / ".." / "scratch")


def test_migration_diagnostic(snapshot: SnapshotAssertion) -> None:
    """Render multiple reasons in observation order at the CLI boundary."""
    reasons = [Blocker(BlockerKind.PROCESS, "123"), Blocker(BlockerKind.UNSAFE, "link")]
    error = MoveRefusedError(Path("/payload"), reasons)
    assert _diagnostic(error) == snapshot, (
        "Render all reasons without Python list syntax"
    )


def test_checkout_alias(task: Task) -> None:
    """A lexical alias cannot allow migrating the physical checkout."""
    checkout = task.root.parent / "real/project"
    checkout.mkdir(parents=True)
    alias = task.root.parent / "alias"
    alias.symlink_to(checkout.parent)
    with pytest.raises(ValueError, match="Cannot migrate the checkout"):
        store.create(task, _DETAILS, alias / "project", checkout)
    assert checkout.is_dir(), "Leave the physical checkout untouched"


def test_install_keeps_verified_directory(task: Task) -> None:
    """A category switch cannot redirect the initial manifest or migrated payload."""
    source = task.root.parent / "payload"
    source.touch()
    category = task.verify_path().parent
    original = task.root / "original"
    other = task.root.parent / "other"
    (other / task.name).mkdir(parents=True)

    def switch(path: Path, data: Manifest) -> None:
        """Change the category name after the new directory has been opened."""
        category.rename(original)
        category.symlink_to(other)
        task.io.install(path, data)

    candidate = dataclasses.replace(
        task, io=dataclasses.replace(task.io, install=switch)
    )
    store.create(candidate, _DETAILS, task.root.parent / "repo", source)
    assert not list((other / task.name).iterdir()), "Do not touch the substitution"
    assert (original / task.name / "scratch.toml").is_file(), "Pin the manifest"
    assert (original / task.name / source.name).is_file(), "Pin the payload"


def test_promotion_keeps_verified_directory(task: Task) -> None:
    """Replace the original manifest even if the category is renamed mid-edit."""
    store.create(task, _DETAILS, task.root.parent)
    category = task.root / Category.EVIDENCE.value
    original = task.root / "original"
    other = task.root.parent / "other"
    (other / task.name).mkdir(parents=True)

    def switch(path: Path, data: Manifest) -> None:
        """Substitute the category immediately before manifest replacement."""
        category.rename(original)
        category.symlink_to(other)
        task.io.replace(path, data)

    candidate = dataclasses.replace(
        task, io=dataclasses.replace(task.io, replace=switch)
    )
    store.update(candidate, _DETAILS, Category.EVIDENCE)
    assert not list((other / task.name).iterdir()), "Do not touch the substitution"
    assert (original / task.name / "scratch.toml").is_file(), "Keep the original"


@pytest.mark.parametrize("stage", ["inspection", "promotion", "rollback"])
def test_substitution_during_promotion(task: Task, stage: str) -> None:
    """Refuse a substituted directory without rewriting either manifest."""
    store.create(task, _DETAILS, task.root.parent)
    saved = task.root / "saved"
    active = task.verify_path()
    evidence = task.root / Category.EVIDENCE.value / task.name
    original = (active / "scratch.toml").read_bytes()

    def substitute(path: Path) -> None:
        """Keep both directories identifiable after the transaction."""
        path.rename(saved)
        path.mkdir()
        (path / "replacement").touch()

    def inspect(path: Path) -> Inspection:
        """Simulate a change just after inspection."""
        if stage == "inspection":
            substitute(path)
        return Inspection()

    def rename(source: Path, target: Path) -> None:
        """Switch the entry at the last possible moment in either direction."""
        if not saved.exists() and (stage == "rollback") == (
            target.parent.samefile(active.parent)
        ):
            substitute(source)
        source.rename(target)

    def replace(path: Path, data: Manifest) -> None:
        """Trigger rollback only for the reverse move."""
        if stage == "rollback":
            raise OSError
        task.io.replace(path, data)

    candidate = dataclasses.replace(
        task,
        runtime=dataclasses.replace(task.runtime, inspect=inspect, rename=rename),
        io=dataclasses.replace(task.io, replace=replace),
    )
    with pytest.raises(ValueError, match="changed"):
        store.update(candidate, _DETAILS, Category.EVIDENCE)
    retained, vacant = (evidence, active) if stage == "rollback" else (active, evidence)
    assert (retained / "replacement").exists(), "Leave the substitute in place"
    assert not vacant.exists(), "Do not move an uninspected task"
    assert (saved / "scratch.toml").read_bytes() == original, "Keep original metadata"


def test_inventory_queries_need_no_commands(task: Task) -> None:
    """Describe and scan can share a reader stripped of every command port."""
    store.create(task, _DETAILS, task.root.parent)

    def forbidden(*_args: object) -> typ.Never:
        """Reject every attempted mutation."""
        pytest.fail("A query invoked a command port")

    runtime = dataclasses.replace(task.runtime, lock=forbidden, rename=forbidden)
    io = dataclasses.replace(task.io, install=forbidden, replace=forbidden)
    reader = functools.partial(Task, runtime=runtime, io=io)
    summary = describe(reader(task.root, task.category, task.name), _NOW)
    assert scan(task.root, _NOW, reader).tasks == [summary], "Both read the same task"


def test_plan_promotion(task: Task) -> None:
    """A promotion plan preserves its input until the caller commits it."""
    store.create(task, _DETAILS, task.root.parent)
    current = task.read()
    edited, moving = store._plan_update(
        current, Metadata(owner="next"), (task.category, Category.EVIDENCE), _NOW
    )
    assert moving, "Require a move across categories"
    assert edited["owner"] == "next", "Plan the owner edit"
    assert current == task.read(), "Keep the original intact"
    assert current != edited, "Prepare a distinct manifest"


def test_task_path_verifier(task: Task) -> None:
    """Supply verification without creating or inspecting any directories."""
    verify = mock.Mock(return_value=task.root.parent / "verified")
    runtime = dataclasses.replace(task.runtime, verify=verify)
    item = dataclasses.replace(task, runtime=runtime)
    assert item.verify_path() == verify.return_value, "Use the verifier's result"
    verify.assert_called_once_with(task.root / task.identifier)
