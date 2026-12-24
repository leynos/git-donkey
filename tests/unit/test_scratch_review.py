"""Check the scratch review boundary with an injected clock and real files.

The inspection double controls activity and the moment a writer changes a
task. The removal adapter must leave unreviewed content intact.
"""

import contextlib
import dataclasses
import datetime as dt
import fcntl
import functools
import hashlib
import logging
import os
import stat
import tempfile
import typing as typ
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from git_donkey import (
    observability,
    scratch_leases,
    scratch_observability,
    scratch_remove,
    scratch_render,
)
from git_donkey.scratch_blockers import Blocker, BlockerKind
from git_donkey.scratch_inspect import Inspection
from git_donkey.scratch_inventory import scan
from git_donkey.scratch_policy import (
    Category,
    Metadata,
    Retention,
    RetentionReason,
    TaskId,
    UnknownEntry,
)
from git_donkey.scratch_review import (
    ConfirmationError,
    Inventory,
    Observation,
    RecoveryAuthorizationError,
    Review,
)
from git_donkey.scratch_runtime import Runtime, locked
from git_donkey.scratch_store import Task
from git_donkey.scratch_token import confirmation
from git_donkey.scratch_transactions import create

_NOW = dt.datetime(2026, 12, 19, tzinfo=dt.UTC)


def _observe(path: Path) -> Inspection:
    """Fingerprint a small fixture without relying on process timing."""
    digest = hashlib.sha256()
    entries = {}
    contents = {}
    for child in (path, *sorted(path.rglob("*"))):
        info = child.stat()
        entries[child] = (info.st_dev, info.st_ino)
        if child.is_file():
            data = child.read_bytes()
            contents[child] = hashlib.sha256(data).digest()
            digest.update(data)
    return Inspection(entries=entries, contents=contents, digest=digest.hexdigest())


def _task(root: Path, category: Category = Category.EXPERIMENTS) -> Task:
    """Create an immediately reviewable resource with a known owner."""
    task = Task(root, category, "demo", Runtime(_NOW, "test", _observe))
    create(
        task, Metadata(purpose="test", hours=0, verification="verified"), root.parent
    )
    return task


@pytest.fixture
def review() -> Review[Path, Inspection]:
    """Use production inventory, locking and withdrawal."""
    return Review(
        lambda path: scan(
            path, _NOW, functools.partial(Task, runtime=Runtime(_NOW, "test", _observe))
        ),
        _NOW,
        _observe,
        locked,
        scratch_remove.Withdrawal(scratch_observability._withdraw_event).withdraw,
        confirmation,
    )


def test_scan_and_preview_preserve_loose_items(
    tmp_path: Path, review: Review[Path, Inspection]
) -> None:
    """Unclassified items block review without altering the inventory."""
    task = _task(tmp_path)
    (tmp_path / "README.md").touch()
    (tmp_path / "unknown").mkdir()
    (tmp_path / "alias").symlink_to(tmp_path / "unknown")
    (tmp_path / "active/broken").mkdir(parents=True)
    before = _observe(tmp_path)
    inventory = scan(tmp_path, _NOW, functools.partial(Task, runtime=task.runtime))
    assert set(inventory.unclassified) == {
        UnknownEntry(name) for name in ("unknown", "alias", "active/broken")
    }, "Reject redirected, unknown and malformed items"
    assert review.preview(task).token is None, "Unknown neighbours block approval"
    assert before == _observe(tmp_path), "Inventory and preview must be read-only"


def test_recovery_receipt(tmp_path: Path, review: Review[Path, Inspection]) -> None:
    """A matching digest alone cannot release recovery data."""
    task = _task(tmp_path, Category.RECOVERY)
    other = _task(tmp_path)
    token = str(review.preview(task).token)
    with pytest.raises(RecoveryAuthorizationError):
        review.remove(task, token, authorize_recovery=False)
    receipt = review.remove(task, token, authorize_recovery=True)
    assert not task.verify_path().exists(), "Remove exactly the authorized task"
    assert [entry.identifier for entry in receipt.retained.tasks] == [
        other.identifier
    ], "Report retained tasks"


def test_late_write_survives(tmp_path: Path, review: Review[Path, Inspection]) -> None:
    """Insert a file after confirmation inspection and before withdrawal."""
    task = _task(tmp_path)
    token = str(review.preview(task).token)

    def race(path: Path) -> Inspection:
        """Simulate a writer just after the last inspection in place."""
        result = _observe(path)
        if path == task.verify_path():
            (path / "late").write_bytes(b"valuable")
        return result

    review = dataclasses.replace(review, inspect=race)
    with pytest.raises(scratch_remove.WithdrawalChangedError) as failure:
        review.remove(task, token, authorize_recovery=False)
    assert (
        scratch_render._diagnostic(failure.value)["error"]
        == "Task changed during withdrawal"
    ), "Render a digest change without an empty list"
    assert (task.verify_path() / "late").exists(), "Restore unreviewed data"


@settings(max_examples=12, deadline=None)
@given(payloads=st.lists(st.binary(min_size=1), min_size=1, max_size=5))
def test_retirement_requires_current_token(payloads: list[bytes]) -> None:
    """Every mutation invalidates the previous review, including same-size edits."""
    service = Review(
        lambda path: scan(
            path, _NOW, functools.partial(Task, runtime=Runtime(_NOW, "test", _observe))
        ),
        _NOW,
        _observe,
        locked,
        scratch_remove.Withdrawal(scratch_observability._withdraw_event).withdraw,
        confirmation,
    )
    with tempfile.TemporaryDirectory() as directory:
        task = _task(Path(directory))
        for index, content in enumerate(payloads):
            stale = str(service.preview(task).token)
            (task.verify_path() / "data").write_bytes(bytes([index]) + content)
            with pytest.raises(ValueError, match="changed"):
                service.remove(task, stale, authorize_recovery=False)
        valid = str(service.preview(task).token)
        service.remove(task, valid, authorize_recovery=False)
        assert not task.verify_path().exists(), "The latest token should succeed"


def test_in_place_change_after_isolation(
    tmp_path: Path, review: Review[Path, Inspection]
) -> None:
    """Preserve even a same-size edit after the quarantine inspection."""
    task = _task(tmp_path)
    payload = task.verify_path() / "data"
    payload.write_bytes(b"old")
    token = str(review.preview(task).token)

    def overwrite(path: Path) -> Inspection:
        """Change the same inode after the detached scan."""
        result = _observe(path)
        if path != task.verify_path():
            (path / "data").write_bytes(b"new")
        return result

    review = dataclasses.replace(review, inspect=overwrite)
    with pytest.raises(ValueError, match="changed"):
        review.remove(task, token, authorize_recovery=False)
    assert payload.read_bytes() == b"new", "Keep the latest contents"


def test_writer_blocked_at_unlink(
    tmp_path: Path, review: Review[Path, Inspection]
) -> None:
    """A writer cannot acquire an existing file during the final unlink."""
    task = _task(tmp_path)
    token = str(review.preview(task).token)
    original = os.unlink
    probes = []

    def probe(name: str, dir_fd: int) -> None:
        """Attempt a nonblocking writer open while the lease must still hold."""
        with pytest.raises((PermissionError, BlockingIOError)):
            os.close(os.open(name, os.O_WRONLY | os.O_NONBLOCK, dir_fd=dir_fd))
        probes.append(name)
        original(name, dir_fd=dir_fd)

    io = scratch_remove.Withdrawal(scratch_observability._withdraw_event, unlink=probe)
    review = dataclasses.replace(review, withdraw=io.withdraw)
    review.remove(task, token, authorize_recovery=False)
    assert probes, "The writer must have reached the unlink boundary"


def test_expired_lease(tmp_path: Path, review: Review[Path, Inspection]) -> None:
    """Force loss of the lease between its last check and the unlink."""
    task = _task(tmp_path)
    token = str(review.preview(task).token)
    original = scratch_remove.check_lease
    expired: list[Path] = []

    def expire(path: Path, leases: dict[Path, int]) -> None:
        """Simulate a delayed unlink after the kernel released the lease."""
        assert fcntl.fcntl(leases[path], fcntl.F_GETLEASE) == fcntl.F_RDLCK, (
            "Lease held at final guard"
        )
        original(path, leases)
        fcntl.fcntl(leases[path], fcntl.F_SETLEASE, fcntl.F_UNLCK)
        expired.append(path)
        assert not path.stat().st_mode & 0o222, "Writers must remain excluded"
        # Root can bypass ordinary permissions. The mode assertion above
        # still exercises write exclusion for unprivileged writers under root.
        if os.getuid():
            with pytest.raises(PermissionError):
                path.write_bytes(b"late")

    io = scratch_remove.Withdrawal(scratch_observability._withdraw_event, guard=expire)
    review = dataclasses.replace(review, withdraw=io.withdraw)
    review.remove(task, token, authorize_recovery=False)
    assert expired, "Exercise lease loss before unlink"
    assert not task.verify_path().exists(), "Complete the reviewed withdrawal"


def test_lost_lease(tmp_path: Path) -> None:
    """A missing or unlocked descriptor cannot authorize unlink."""
    path = tmp_path / "file"
    with path.open("wb") as stream:
        for leases in ({}, {path: stream.fileno()}):
            with pytest.raises(ValueError, match="writer"):
                scratch_remove.check_lease(path, leases)


def test_linked_payload(tmp_path: Path, review: Review[Path, Inspection]) -> None:
    """A hard link must not expose permission changes outside the task."""
    task = _task(tmp_path)
    path = task.verify_path() / "data"
    path.touch()
    (path.parent / "alias").hardlink_to(path)
    token = str(review.preview(task).token)
    with pytest.raises(ValueError, match="linked"):
        review.remove(task, token, authorize_recovery=False)
    assert path.samefile(path.parent / "alias"), "Refuse before unlink"


def test_rollback_events(
    tmp_path: Path,
    review: Review[Path, Inspection],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Failure leaves the task writable and records only bounded outcomes."""
    task = _task(tmp_path)
    manifest = task.verify_path() / "scratch.toml"
    before = manifest.stat().st_mode
    token = str(review.preview(task).token)
    caplog.set_level(logging.INFO)
    recorder = observability.LoggingRecorder(logging.getLogger(__name__))
    review = dataclasses.replace(
        review,
        withdraw=scratch_observability._timed(
            recorder, "scratch_withdraw", review.withdraw
        ),
    )

    def fail(_file: str, dir_fd: int) -> None:
        """Verify that removal owns the sidecar lock at unlink."""
        fd = os.open(tmp_path, os.O_RDONLY)
        try:
            with pytest.raises((PermissionError, BlockingIOError)):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)
        raise PermissionError(dir_fd)

    observed = scratch_observability._ObservedRemoval(
        review, scratch_observability._event
    )
    with pytest.raises(ValueError, match="changed"):
        observed.remove(task, "wrong", authorize_recovery=False)
    io = scratch_remove.Withdrawal(scratch_observability._withdraw_event, unlink=fail)
    failing = dataclasses.replace(
        observed, service=dataclasses.replace(review, withdraw=io.withdraw)
    )
    with pytest.raises(PermissionError):
        failing.remove(task, token, authorize_recovery=False)
    assert manifest.stat().st_mode == before, "Restore the original permissions"
    observed.remove(task, str(review.preview(task).token), authorize_recovery=False)
    events = {getattr(record, "result", None) for record in caplog.records}
    assert {"token_mismatch", "rollback", "removed"} <= events, events
    assert any(
        getattr(r, "operation", None) == "scratch_withdraw"
        and hasattr(r, "duration_seconds")
        for r in caplog.records
    ), "Time the removal boundary"


def test_preview_never_mutates(
    tmp_path: Path, review: Review[Path, Inspection]
) -> None:
    """Preview needs neither lock nor withdrawal capability."""

    def forbidden(*_args: object) -> typ.Never:
        """Reject every attempted mutation."""
        pytest.fail("A query invoked a command port")

    service = dataclasses.replace(review, lock=forbidden, withdraw=forbidden)
    assert service.preview(_task(tmp_path)).token, "Preview issues a review token"


def test_inventory_read_error(tmp_path: Path) -> None:
    """Distinguish unavailable storage from malformed manifests."""
    task = _task(tmp_path)

    def fail(
        _path: Path, _category: Category, _directory: int | None = None
    ) -> typ.Never:
        """Simulate a filesystem read failure."""
        raise PermissionError

    io = dataclasses.replace(task.io, read=fail)
    with pytest.raises(PermissionError):
        scan(tmp_path, _NOW, functools.partial(Task, runtime=task.runtime, io=io))


def test_substitution(tmp_path: Path, review: Review[Path, Inspection]) -> None:
    """An identical replacement after inspection must survive withdrawal."""
    task = _task(tmp_path)
    (task.verify_path() / "data").touch()
    token = str(review.preview(task).token)

    def swap(path: Path) -> Inspection:
        """Keep the original inode alive while installing a new file."""
        observed = _observe(path)
        if path != task.verify_path():
            (path / "data").rename(path / "saved")
            (path / "data").touch()
        return observed

    service = dataclasses.replace(review, inspect=swap)
    with pytest.raises(ValueError, match="changed"):
        service.remove(task, token, authorize_recovery=False)
    assert (task.verify_path() / "data").exists(), "Keep the replacement"


@pytest.mark.parametrize("flag", [stat.S_ISUID, stat.S_ISGID])
def test_privileged_payload(
    tmp_path: Path, review: Review[Path, Inspection], flag: int
) -> None:
    """Never modify or remove a privileged payload."""
    task = _task(tmp_path)
    payload = task.verify_path() / "data"
    payload.touch()
    payload.chmod(0o750 | flag)
    token = str(review.preview(task).token)
    with pytest.raises(ValueError, match="privileged"):
        review.remove(task, token, authorize_recovery=False)
    assert payload.stat().st_mode & flag, "Keep the privileged file intact"


def test_memory_review() -> None:
    """Both review phases accept opaque handles without a filesystem."""

    @dataclasses.dataclass(frozen=True, slots=True)
    class Reader:
        """Supply a task without opening a file."""

        identifier: TaskId
        root: str = "inbox"

        def confirmation(self, digest: str) -> str:
            """Include the observation in a deterministic test token."""
            return f"{self.identifier}-{digest}"

        category: Category = Category.EXPERIMENTS

        def retention(self) -> Retention:
            """Return an expired experiment."""
            return Retention(self.category, "session", _NOW, reproducible=False)

        def verify_path(self) -> str:
            """Supply a logical address for the observation port."""
            return f"{self.root}:entry"

    def forbidden(*_args: object) -> typ.Never:
        """Fail on writes or emitted events."""
        pytest.fail("A preview must only query")

    reader = Reader(TaskId("experiments/example"))
    service = Review[str, Observation](
        lambda _: Inventory(),
        _NOW,
        lambda _: Observation(digest="first"),
        forbidden,
        forbidden,
        lambda _path, digest: reader.confirmation(digest),
    )
    preview = service.preview(reader)
    assert preview.token == reader.confirmation("first"), (
        "Use the supplied token adapter"
    )
    assert preview.identifier == reader.identifier, "Keep logical identity"
    assert preview.expires_at == _NOW, "Leave the expiry as a domain instant"
    assert preview.reason is RetentionReason.EXPIRED, "Review the supplied snapshot"
    removed: list[str] = []
    events: list[str] = []
    command = dataclasses.replace(
        service,
        lock=lambda _: contextlib.nullcontext(),
        withdraw=lambda location, _observation, _inspect: removed.append(location),
    )
    observed = scratch_observability._ObservedRemoval(
        command, lambda _category, result: events.append(result)
    )
    receipt = observed.remove(reader, str(preview.token), authorize_recovery=False)
    assert receipt.removed == reader.identifier, "Identify the confirmed task"
    assert removed == ["inbox:entry"], "Pass the adapter's opaque handle through"
    assert events == ["eligible", "removed"], "Emit command outcomes"


def test_preview_isolated(tmp_path: Path, review: Review[Path, Inspection]) -> None:
    """Preview keeps its own lists even when an adapter reuses a snapshot."""
    task = _task(tmp_path)
    busy = Blocker(BlockerKind.PROCESS, "123")
    observation = Inspection(
        hazards=[busy], git_state=[Blocker(BlockerKind.PUBLICATION)]
    )
    inventory = Inventory(unclassified=[UnknownEntry("unknown")])
    service = dataclasses.replace(
        review, inspect=lambda _: observation, inventory=lambda _: inventory
    )
    preview = service.preview(task)
    assert observation.blockers == [busy], "Preserve the adapter's reasons"
    assert preview.token is None, "A blocked observation must retain the task"
    preview.git_state.clear()
    preview.unclassified.clear()
    assert observation.git_state, "No shared Git evidence"
    assert inventory.unclassified, "No shared inventory lists"


def test_mode_restore(tmp_path: Path) -> None:
    """The lease context owns and reverses the temporary mode change."""
    payload = tmp_path / "data"
    payload.touch()
    original = 0o640
    payload.chmod(original)
    with scratch_leases.make_read_only_and_lease(_observe(tmp_path)) as leases:
        assert payload in leases, "Hold the descriptor until exit"
        assert not payload.stat().st_mode & 0o222, "Prevent writes"
    assert stat.S_IMODE(payload.stat().st_mode) == original, "Restore retained file"


def test_lease_identity_mismatch(tmp_path: Path) -> None:
    """A replacement with identical bytes cannot borrow the reviewed identity."""
    path = tmp_path / "data"
    path.touch()
    observed = _observe(tmp_path)
    path.rename(tmp_path / "original")
    path.touch()
    with (
        pytest.raises(ValueError, match="changed during removal"),
        scratch_leases.make_read_only_and_lease(observed),
    ):
        pytest.fail("A replacement inode cannot acquire the reviewed lease")


def test_digest_checked_under_lease(tmp_path: Path) -> None:
    """Detect a stale digest during the leased verification step."""
    path = tmp_path / "data"
    path.touch()
    observed = _observe(tmp_path)
    acquire = scratch_leases._acquire_read_lease
    path.write_bytes(b"edited")
    leased = []

    def change(fd: int) -> None:
        """Observe the lease immediately before digest verification."""
        acquire(fd)
        assert fcntl.fcntl(fd, fcntl.F_GETLEASE) == fcntl.F_RDLCK, "Hold read lease"
        leased.append(fd)

    with (
        pytest.raises(ValueError, match="changed after isolation"),
        scratch_leases.make_read_only_and_lease(observed, acquire=change),
    ):
        pytest.fail("Recheck under lease")
    assert leased, "Acquire the lease before checking contents"


def test_withdraw_lost_lease(tmp_path: Path, review: Review[Path, Inspection]) -> None:
    """Refuse removal if a lease is lost before the final guard."""
    task = _task(tmp_path)
    token = str(review.preview(task).token)
    original = scratch_remove.check_lease

    def release(path: Path, leases: dict[Path, int]) -> None:
        """Force the kernel lease to drop before testing it."""
        fd = leases[path]
        assert fcntl.fcntl(fd, fcntl.F_GETLEASE) == fcntl.F_RDLCK, (
            "Acquire before unlink"
        )
        fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_UNLCK)
        original(path, leases)

    io = scratch_remove.Withdrawal(scratch_observability._withdraw_event, guard=release)
    review = dataclasses.replace(review, withdraw=io.withdraw)
    with pytest.raises(ValueError, match="writer"):
        review.remove(task, token, authorize_recovery=False)
    assert task.read()["purpose"] == "test", "Retain the task"


def test_withdrawal_blocker(tmp_path: Path) -> None:
    """A new dependency after isolation must reach the user through the renderer."""
    current = Inspection(hazards=[Blocker(BlockerKind.PROCESS, "321")])
    with pytest.raises(scratch_remove.WithdrawalChangedError) as failure:
        scratch_remove._verify(tmp_path, current, Inspection(), lambda _: None)
    assert failure.value.isolated == tmp_path, "Retain the isolated location"
    assert failure.value.blockers == current.blockers, "Keep blocker details"
    error = scratch_render._diagnostic(failure.value)
    assert (
        error["error"] == f"Task changed during withdrawal: Process 321 uses {tmp_path}"
    ), "Report the observed process"


def test_decision_events(tmp_path: Path, review: Review[Path, Inspection]) -> None:
    """Emit the decision sequence at the command boundary for both refusals."""
    task = _task(tmp_path, Category.RECOVERY)
    events: list[str] = []
    observed = scratch_observability._ObservedRemoval(
        review, lambda _, outcome: events.append(outcome)
    )
    token = str(review.preview(task).token)
    with pytest.raises(RecoveryAuthorizationError):
        observed.remove(task, token, authorize_recovery=False)
    assert events == ["eligible", "recovery_refused"], (
        "Distinguish a missing recovery authorization"
    )
    events.clear()
    (tmp_path / "unknown").touch()
    with pytest.raises(ConfirmationError):
        observed.remove(task, token, authorize_recovery=True)
    assert events == ["blocked", "token_mismatch"], (
        "Recheck the inventory before confirmation"
    )


def test_withdrawal_rollback_order(tmp_path: Path) -> None:
    """A refused lease must restore the task before removing the staging directory."""
    task = _task(tmp_path)
    source = task.verify_path()
    moves: list[tuple[Path, Path]] = []
    stage = source.parent / "staging"

    def rename(before: Path, after: Path) -> None:
        """Observe quarantine and restoration."""
        moves.append((before, after))
        before.rename(after)

    def refuse(_fd: int) -> None:
        """Simulate a filesystem without lease support."""
        msg = "no leases"
        raise OSError(msg)

    def cleanup(path: Path, fd: int | None) -> None:
        """Only the empty staging directory may be removed."""
        assert path == stage, "Keep all reviewed entries"
        assert fd is None, "Use the absolute staging path"
        assert task.read()["purpose"] == "test", "Restore before staging cleanup"
        path.rmdir()

    stage.mkdir()
    adapter = scratch_remove.Withdrawal(
        scratch_observability._withdraw_event,
        stage=lambda _: stage,
        rename=rename,
        rmdir=cleanup,
        acquire=refuse,
    )
    with pytest.raises(OSError, match="no leases"):
        adapter.withdraw(source, _observe(source), _observe)
    isolated = stage / source.name
    assert moves == [(source, isolated), (isolated, source)], "Reverse the rename"
    assert not stage.exists(), "Clean up the empty staging directory"


def test_occupied_rollback_path(tmp_path: Path) -> None:
    """An occupied task name preserves the original refusal and recovery location."""
    task = _task(tmp_path)
    path = task.verify_path()
    reviewed = _observe(path)
    blocker = Blocker(BlockerKind.PROCESS, "321")

    def conflict(_isolated: Path) -> Inspection:
        """Reserve the original name while the reviewed task is isolated."""
        path.mkdir()
        return Inspection(hazards=[blocker])

    adapter = scratch_remove.Withdrawal(scratch_observability._withdraw_event)
    with pytest.raises(scratch_remove.WithdrawalChangedError) as failure:
        adapter.withdraw(path, reviewed, conflict)
    assert failure.value.blockers == [blocker], "Preserve the cause"
    assert (failure.value.isolated / "scratch.toml").is_file(), "Keep the original"
    assert not list(path.iterdir()), "Keep the replacement untouched"


@settings(deadline=None)
@given(order=st.permutations(["first", "second", "third"]))
def test_lease_lifetime_across_orders(order: list[str]) -> None:
    """Every earlier lease remains live until the whole batch leaves scope."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        paths = [root / name for name in order]
        for path in paths:
            path.touch()
        observed = _observe(root)
        observed.contents = {path: observed.contents[path] for path in paths}
        held: dict[Path, int] = {}

        def acquire(fd: int) -> None:
            """Check all previous leases during the next acquisition."""
            for path in held:
                scratch_leases.check_lease(path, held)
            scratch_leases._acquire_read_lease(fd)
            held[paths[len(held)]] = fd

        with scratch_leases.make_read_only_and_lease(
            observed, acquire=acquire
        ) as leases:
            assert list(leases) == paths, "Acquire in inventory order"
            for path in paths:
                scratch_leases.check_lease(path, leases)
        for path in paths:
            fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
            os.close(fd)
