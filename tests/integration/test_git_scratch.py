"""Exercise the Cyclopts boundary against real sidecars.

Invoke the scratch command from a nested directory in a temporary Git checkout.
Check the JSON reports against the manifests, payloads and migration sources
that survive each operation.
"""

import collections.abc as cabc
import datetime as dt
import json
import logging
import os
import re
import tomllib
import types
import typing as typ
from pathlib import Path

import pytest
import tomli_w
from git import GitError, Repo
from syrupy.assertion import SnapshotAssertion

from git_donkey import scratch
from git_donkey.plonk_adapters import _REPOSITORY_LOCATION_ENV
from git_donkey.scratch import main
from git_donkey.scratch_inspect import Inspection, inspect_source
from git_donkey.scratch_recognition import Miss, Process, UserManager
from git_donkey.scratch_user_manager import reread
from tests.observability_helpers import RecordingRecorder
from tests.scratch_process_table import MANAGER, DeniedTable, add_process

_USAGE_ERROR = 2


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Start in a subdirectory so placement must use Git discovery."""
    for key in ("WORKTREE_PATH", *_REPOSITORY_LOCATION_ENV):
        monkeypatch.delenv(key, raising=False)
    procfs = tmp_path / "proc"
    (procfs / "self/fd").mkdir(parents=True)
    (procfs / "self/mountinfo").touch()
    repo = tmp_path / "checkout"
    Repo.init(repo).close()
    nested = repo / "src"
    nested.mkdir()
    monkeypatch.chdir(nested)
    return tmp_path / "checkout.scratch"


type _Manager = cabc.Callable[[int], UserManager | Miss]


def _inputs(procfs: Path, user_manager: _Manager | None = None) -> scratch.Inputs:
    """Use a fixed observation instant and an isolated process table."""
    return scratch.Inputs(
        dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
        procfs,
        "tester",
        os.getuid(),
        user_manager,
    )


type _Run = cabc.Callable[..., dict[str, typ.Any]]


@pytest.fixture
def run_scratch(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, snapshot: SnapshotAssertion
) -> _Run:
    """Compare each complete JSON line with its independent command snapshot."""

    def run(
        *args: str,
        procfs: Path | None = None,
        user_manager: _Manager | None = None,
    ) -> dict[str, typ.Any]:
        """Check the wire format before exposing the report to the scenario."""
        inputs = _inputs(procfs or tmp_path / "proc", user_manager)
        main(list(args), inputs=inputs)
        streams = capsys.readouterr()
        assert not streams.err, "No error stream on success"
        output = streams.out.replace(f"{tmp_path}/", "fixture/")
        output = re.sub(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{6})?\+00:00",
            "<utc>",
            output,
        )
        output = re.sub(r'"[0-9a-f]{64}"', '"<digest>"', output)
        # The manifest includes the absolute repository path, so its byte
        # count varies with pytest's temporary directory on each machine.
        output = re.sub(
            r'("(?:size|bytes_removed)": )[1-9][0-9]*', r"\1<bytes>", output
        )
        assert output.endswith("\n"), "Terminate the report"
        assert output.removesuffix("\n") == snapshot, "Verify the entire JSON line"
        return json.loads(streams.out)

    return run


type _Refuse = cabc.Callable[..., None]


@pytest.fixture
def refuse(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> _Refuse:
    """Bind the same process table for command refusals as for success."""

    def check(
        reason: str,
        *args: str,
        kind: str = "refusal",
        locate: cabc.Callable[[], Path] | None = None,
    ) -> None:
        """Compare every byte of the failure stream."""
        with pytest.raises(SystemExit) as failure:
            main(list(args), inputs=_inputs(tmp_path / "proc"), locate=locate)
        assert failure.value.code == 1, "The workflow must reject the request"
        result = capsys.readouterr()
        assert not result.out, "No success report should accompany an error"
        expected = {"error": reason, "error_kind": kind}
        assert result.err == json.dumps(expected) + "\n", "Complete failure diagnostic"

    return check


def test_creation_and_promotion(
    checkout: Path, refuse: _Refuse, run_scratch: _Run
) -> None:
    """Keep provenance and payload together when promoting an experiment."""
    result = run_scratch(
        "create", "experiments", "demo", "--purpose", "try", "--pr", "42"
    )
    path = checkout / "experiments/demo"
    data = tomllib.loads((path / "scratch.toml").read_text())
    expected = {
        "sidecar": str(checkout),
        "category": "experiments",
        "path": str(path),
        "manifest": str(path / "scratch.toml"),
        "retention": "experiment",
        "expires_at": data["expires_at"],
    }
    assert result == expected, (
        "Report the installed manifest and absolute task location"
    )
    expiry = dt.datetime.fromisoformat(result["expires_at"])
    assert expiry - dt.datetime.fromisoformat(data["created_at"]) == dt.timedelta(
        days=2
    ), "expiry must be 48 hours after creation"
    (path / "patch").touch()
    run_scratch(
        "update",
        "experiments",
        "demo",
        "--to",
        "recovery",
        "--verification",
        "apply check",
        "--hours",
        "0",
    )
    promoted = checkout / "recovery/demo"
    assert (promoted / "patch").exists(), "promotion must include the payload"
    review = run_scratch("clean", "recovery", "demo")
    refuse(
        "Recovery removal requires --authorize-recovery",
        "clean",
        "recovery",
        "demo",
        "--confirm",
        review["token"],
    )
    assert promoted.exists(), "ordinary confirmation cannot remove recovery data"
    run_scratch(
        "clean",
        "recovery",
        "demo",
        "--confirm",
        review["token"],
        "--authorize-recovery",
    )
    assert not promoted.exists(), "exact authorization releases a reviewed item"


def test_preview_is_bound_to_contents(
    checkout: Path, refuse: _Refuse, run_scratch: _Run
) -> None:
    """Reject changed contents and unclassified neighbours."""
    args = ["clean", "cache", "demo"]
    run_scratch(
        "create",
        "cache",
        "demo",
        "--purpose",
        "build",
        "--reproducible",
        "--hours",
        "0",
    )
    preview = run_scratch(*args)
    task = checkout / "cache/demo"
    (task / "extra").touch()
    refuse("Blocked or changed candidate", *args, "--confirm", preview["token"])
    (checkout / "loose").touch()
    assert run_scratch("audit")["unclassified"], "loose data must be visible"
    assert not run_scratch(*args)["token"], "loose data blocks authorization"
    assert task.exists(), "stale confirmation must preserve the task"


def test_migration(checkout: Path, run_scratch: _Run) -> None:
    """Move an ordinary file only after explicit classification."""
    source = checkout.parent / "report"
    source.touch()
    assert run_scratch("inventory", str(source.parent))[str(source)] == "file", (
        "flat inventory classifies files"
    )
    run_scratch("migrate", "evidence", "gate", str(source), "--purpose", "log")
    assert (checkout / "evidence/gate/report").exists(), (
        "migration must move the named source"
    )
    assert not source.exists(), "migration should not leave a duplicate"


def test_refuse_redirected_category(checkout: Path, refuse: _Refuse) -> None:
    """Do not write a manifest through a symlink."""
    checkout.mkdir()
    (checkout / "active").symlink_to(checkout.parent)
    refuse(
        f"Refusing redirected path {checkout / 'active/escape'}",
        "create",
        "active",
        "escape",
        "--purpose",
        "test",
    )
    assert not (checkout.parent / "escape").exists(), (
        "category must stay inside the sidecar"
    )


def test_unexpired_experiment(
    checkout: Path, refuse: _Refuse, run_scratch: _Run
) -> None:
    """A confirmation cannot bypass the default retention period."""
    run_scratch("create", "experiments", "live", "--purpose", "test")
    args = ["clean", "experiments", "live"]
    review = run_scratch(*args)
    assert review["token"] is None, "A live experiment cannot be released"
    assert "unexpired" in review["blockers"], "The preview must explain retention"
    refuse(
        "Blocked or changed candidate: unexpired",
        *args,
        "--confirm",
        "unreviewed",
    )
    assert (checkout / "experiments/live").is_dir(), "Keep the live experiment"


def test_unique_cache_data(checkout: Path, refuse: _Refuse, run_scratch: _Run) -> None:
    """Even immediately expired caches require reproducibility at creation."""
    args = ["create", "cache", "unique", "--purpose", "test", "--hours", "0"]
    refuse("Cache data must be reproducible", *args, "--no-reproducible")
    task = checkout / "cache/unique"
    assert not task.exists(), "Invalid cache creation must fail before writing"
    run_scratch(*args, "--reproducible")
    manifest = task / "scratch.toml"
    data = tomllib.loads(manifest.read_text())
    data["reproducible"] = False
    manifest.write_text(tomli_w.dumps(data))
    audit = run_scratch("audit")
    assert str(task) in audit["unclassified"], "Reject externally corrupted caches"
    refuse("Cache data must be reproducible", "clean", "cache", "unique")
    assert manifest.exists(), "Do not remove the invalid cache"


def test_recovery_downgrade(checkout: Path, refuse: _Refuse, run_scratch: _Run) -> None:
    """An update cannot bypass the separate recovery authorization."""
    run_scratch(
        "create",
        "recovery",
        "bundle",
        "--purpose",
        "save",
        "--verification",
        "verified refs",
    )
    refuse(
        "Cannot downgrade recovery retention",
        "update",
        "recovery",
        "bundle",
        "--to",
        "experiments",
    )
    assert (checkout / "recovery/bundle/scratch.toml").is_file(), (
        "Keep recovery retention"
    )
    assert not (checkout / "experiments/bundle").exists(), "Do not relocate the task"


def test_expiry_extends_beside_links(checkout: Path, run_scratch: _Run) -> None:
    """A task holding links can be renewed, and cleanup still refuses it."""
    run_scratch("create", "cache", "venv", "--purpose", "test", "--reproducible")
    path = checkout / "cache/venv"
    (path / "python").symlink_to("/usr/bin/python3")

    report = run_scratch("update", "cache", "venv", "--hours", "0")
    preview = run_scratch("clean", "cache", "venv")

    assert report["expires_at"] == "2026-01-01T00:00:00+00:00", "Apply the expiry"
    assert preview["blockers"] == [f"Unsafe entry or mount at {path / 'python'}"], (
        "Cleanup keeps its checks"
    )
    assert preview["token"] is None, "A refused tree cannot be confirmed"


def test_migration_with_symlink(checkout: Path, refuse: _Refuse) -> None:
    """Never import an external reference nested inside a source directory."""
    source = checkout.parent / "payload"
    source.mkdir()
    link = source / "link"
    link.symlink_to(checkout.parent)
    refuse(
        f"Unsafe entry or mount at {link}",
        "migrate",
        "evidence",
        "gate",
        str(source),
        "--purpose",
        "test",
    )
    assert link.is_symlink(), "Keep the blocked source intact"
    assert not (checkout / "evidence/gate").exists(), "Do not create a partial task"


@pytest.mark.parametrize("reason", ["checkout", "sidecar", "manifest"])
def test_protected_migration_sources(
    checkout: Path, refuse: _Refuse, reason: str
) -> None:
    """Test checkout and sidecar containment independently."""
    parent = checkout.parent
    container = parent / "container"
    container.mkdir()
    manifest = parent / "scratch.toml"
    manifest.touch()
    root = container / "sidecar"
    source = {
        "checkout": parent / "checkout",
        "sidecar": container,
        "manifest": manifest,
    }[reason]
    refuse(
        {
            "checkout": "Cannot migrate the checkout or a parent",
            "manifest": "Cannot migrate an existing manifest",
            "sidecar": "Cannot migrate from or around the sidecar",
        }[reason],
        "migrate",
        "evidence",
        "gate",
        str(source),
        "--purpose",
        "test",
        "--root",
        str(root),
    )
    assert source.exists(), "Keep protected paths intact"
    assert not (root / "evidence/gate").exists(), "Do not create a partial task"


def test_negative_lifetime(checkout: Path, refuse: _Refuse) -> None:
    """Reject negative lifetimes before allocating the task."""
    refuse(
        "Lifetime cannot be negative",
        "create",
        "active",
        "demo",
        "--purpose",
        "try",
        "--hours",
        "-1",
    )
    assert not (checkout / "active/demo").exists(), "Invalid lifetime creates no task"


def test_edit_preserves_expiry(checkout: Path, run_scratch: _Run) -> None:
    """Updating purpose must not reset an explicitly selected lifetime."""
    created = run_scratch(
        "create", "experiments", "demo", "--purpose", "old", "--hours", "1"
    )
    run_scratch("update", "experiments", "demo", "--purpose", "new")
    data = tomllib.loads((checkout / "experiments/demo/scratch.toml").read_text())
    assert data["expires_at"] == created["expires_at"], "Keep the original deadline"
    assert data["purpose"] == "new", "Apply the requested metadata edit"


def test_overflow(checkout: Path, refuse: _Refuse) -> None:
    """Distinguish an out-of-range lifetime from malformed input."""
    refuse(
        "Python int too large to convert to C int",
        "create",
        "experiments",
        "overflow",
        "--purpose",
        "test",
        "--hours",
        str(10**15),
        kind="overflow",
    )
    assert not checkout.exists(), "Fail before creating the sidecar"


def test_incomplete_process_review(checkout: Path, run_scratch: _Run) -> None:
    """An opaque process needs manual review and cannot hide observed use."""
    proc = checkout.parent / "proc/124"
    (proc / "fd").mkdir(parents=True)
    (proc / "maps").touch()

    class DeniedProc(Path):
        """Simulate an inaccessible descriptor directory."""

        def iterdir(self) -> cabc.Generator[typ.Self]:
            """Deny listing this PID's descriptors only."""
            if self == proc / "fd":
                raise PermissionError
            yield from super().iterdir()

    table = DeniedProc(proc.parent)
    run_scratch("create", "experiments", "demo", "--purpose", "try", "--hours", "0")
    args = ["clean", "experiments", "demo"]
    report = run_scratch(*args, procfs=table)
    assert report["token"] is None, report
    assert "124" in str(report["blockers"]), report
    assert run_scratch(*args, "--reviewed-pid", "124", procfs=table)["token"], (
        "Allow a reviewed inspection gap"
    )
    (proc / "cwd").symlink_to(checkout / "experiments/demo")
    assert run_scratch(*args, "--reviewed-pid", "124", procfs=table)["token"] is None, (
        "Known activity always blocks"
    )


@pytest.fixture
def managed(checkout: Path, run_scratch: _Run) -> Path:
    """Run a user manager and its helper beside one task of each writer."""
    proc = checkout.parent / "proc"
    for pid, comm, parent in ((100, "systemd", 1), (101, "(sd-pam)", 100)):
        facts = Process(comm, parent=parent, session=100, started=500)
        add_process(proc, pid, facts)
    for name in ("demo", "promoted"):
        run_scratch("create", "experiments", name, "--purpose", "try", "--hours", "0")
    (checkout.parent / "report").touch()
    return DeniedTable(proc)


def _recognizing(_: int) -> UserManager:
    """Report PID 100 as the manager."""
    return MANAGER


def _writers(checkout: Path) -> list[list[str]]:
    """Name the commands that move or remove data."""
    promotion = ["--to", "recovery", "--verification", "apply check"]
    report = str(checkout.parent / "report")
    return [
        ["migrate", "evidence", "gate", report, "--purpose", "log"],
        ["update", "experiments", "promoted", *promotion],
    ]


def test_a_recognized_user_manager_needs_no_review(
    checkout: Path, managed: Path, run_scratch: _Run
) -> None:
    """Clean, migrate and promote without naming either process."""
    args = ["clean", "experiments", "demo"]
    for writer in [args, *_writers(checkout)]:
        report = run_scratch(*writer, procfs=managed, user_manager=_recognizing)
    token = run_scratch(*args, procfs=managed, user_manager=_recognizing)["token"]
    assert token, report
    run_scratch(*args, "--confirm", token, procfs=managed, user_manager=_recognizing)

    assert not (checkout / "experiments/demo").exists(), "the task is removed"
    assert (checkout / "evidence/gate/report").exists(), "the file is migrated"
    assert (checkout / "recovery/promoted").exists(), "the task is promoted"


def test_the_command_logs_what_came_of_asking(
    managed: Path, run_scratch: _Run, caplog: pytest.LogCaptureFixture
) -> None:
    """The command supplies the real recorder beside the query."""
    caplog.set_level(logging.INFO, logger="git_donkey.scratch_observability")

    run_scratch(
        "clean", "experiments", "demo", procfs=managed, user_manager=_recognizing
    )

    outcomes = [
        record.__dict__["result"]
        for record in caplog.records
        if record.__dict__["operation"] == "scratch_user_manager"
    ]
    assert outcomes == ["recognized"], caplog.text


def test_the_command_times_the_question(managed: Path) -> None:
    """The question has a span of its own, once for the inspection that asks."""
    recorder = RecordingRecorder()

    main(
        ["clean", "experiments", "demo"],
        inputs=_inputs(managed, _recognizing),
        recorder=recorder,
    )

    operations = recorder.span_operations()
    assert operations == ["scratch_user_manager", "scratch_inspect"], operations


def test_without_a_user_manager_both_processes_are_reviewed(
    checkout: Path,
    managed: Path,
    run_scratch: _Run,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Report both processes, give no token and move nothing."""
    preview = run_scratch("clean", "experiments", "demo", procfs=managed)
    assert preview["token"] is None, preview
    assert preview["blockers"] == [
        "Process inspection incomplete for PID 100",
        "Process inspection incomplete for PID 101",
    ], preview

    for writer in _writers(checkout):
        with pytest.raises(SystemExit):
            run_scratch(*writer, procfs=managed)
        refusal = capsys.readouterr().err
        assert "incomplete for PID 100" in refusal, refusal
        assert "incomplete for PID 101" in refusal, refusal

    assert (checkout.parent / "report").exists(), "the source stays"
    assert (checkout / "experiments/promoted").exists(), "the task stays"


def test_a_recognized_process_using_the_task_blocks_the_command(
    checkout: Path, managed: Path, run_scratch: _Run
) -> None:
    """Recognition passes over a denial, never an observed use."""
    held = (checkout / "experiments/demo").stat()
    device = f"{os.major(held.st_dev):02x}:{os.minor(held.st_dev):02x}"
    (managed / "101/maps").write_text(
        f"0-1 r--p 0 {device} {held.st_ino} /held\n", encoding="utf-8"
    )

    preview = run_scratch(
        "clean", "experiments", "demo", procfs=managed, user_manager=_recognizing
    )

    assert preview["token"] is None, preview
    assert preview["blockers"] == [
        f"Process 101 uses {checkout / 'experiments/demo'}"
    ], preview


def test_the_command_asks_the_host_s_user_manager_by_default(
    checkout: Path,
    managed: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``main`` supplies the query and passes it on to every inspection."""

    def inspect(path: Path, *, procfs: Path, **kept: typ.Any) -> Inspection:  # ruff: ignore[any-type]
        """Keep what the command chose, but not the host's processes."""
        assert procfs == Path("/proc"), "the command reads the host's table"
        return inspect_source(path, procfs=managed, **kept)

    monkeypatch.setattr(scratch, "reread", lambda _, *look: reread(managed, *look))
    monkeypatch.setattr(scratch, "query_user_manager", _recognizing)
    monkeypatch.setattr(scratch, "inspect_source", inspect)

    main(["clean", "experiments", "demo"])

    report = json.loads(capsys.readouterr().out)
    assert report["token"], report


def test_identity_projection(
    checkout: Path, refuse: _Refuse, run_scratch: _Run
) -> None:
    """Expose absolute paths while binding confirmation to one sidecar."""
    args = ["experiments", "one"]
    other = checkout.parent / "other"
    for root in (checkout, other):
        report = run_scratch(
            "create",
            *args,
            "--purpose",
            "test",
            "--hours",
            "0",
            "--root",
            str(root),
        )
        assert report["path"] == str(root / "experiments/one"), (
            "Report the installed path"
        )
    preview = run_scratch("clean", *args)
    assert preview["path"] == run_scratch("audit")["tasks"][0]["path"], (
        "Use consistent absolute paths"
    )
    refuse(
        "Blocked or changed candidate",
        "clean",
        *args,
        "--root",
        str(other),
        "--confirm",
        preview["token"],
    )
    result = run_scratch("clean", *args, "--confirm", preview["token"])
    assert result["removed"] == preview["path"], "Identify the confirmed deletion"


def test_confirmation_survives_a_resized_task_directory(
    checkout: Path, run_scratch: _Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Withdrawal moves the task, which may change the directory's own size.

    XFS stores a small directory's parent inode number inside it, so a move to
    a parent with a wider or narrower number resizes an unchanged task. The
    stand-in here makes the size follow the parent's name on any filesystem.
    """
    task = checkout / "experiments/one"
    real_lstat = Path.lstat

    def lstat(path: Path) -> os.stat_result | types.SimpleNamespace:
        """Report a parent-dependent size for the task directory alone."""
        info = real_lstat(path)
        if path.name != task.name or not path.joinpath("scratch.toml").is_file():
            return info
        fields = ("st_dev", "st_ino", "st_mode", "st_mtime_ns", "st_ctime_ns")
        return types.SimpleNamespace(
            st_size=info.st_size + len(path.parent.name),
            **{name: getattr(info, name) for name in fields},
        )

    args = ["experiments", "one"]
    run_scratch("create", *args, "--purpose", "test", "--hours", "0")
    monkeypatch.setattr(Path, "lstat", lstat)
    preview = run_scratch("clean", *args)

    result = run_scratch("clean", *args, "--confirm", preview["token"])

    assert result["removed"] == str(task), "An unchanged task must be removed"
    assert not task.exists(), "Complete the confirmed removal"


@pytest.mark.parametrize(
    ("failure", "kind"),
    [(PermissionError("read denied"), "io"), (GitError("checkout unavailable"), "git")],
)
def test_failure_stream(
    failure: Exception,
    kind: str,
    refuse: _Refuse,
) -> None:
    """Classify operational errors separately from policy refusals."""

    def fail() -> typ.Never:
        """Fail at checkout discovery before any side effects."""
        raise failure

    refuse(str(failure), "audit", kind=kind, locate=fail)


def test_missing_procfs(checkout: Path, run_scratch: _Run) -> None:
    """Fail closed when the process table is unavailable."""
    (checkout.parent / "proc/self/fd").rmdir()
    run_scratch("create", "experiments", "test", "--purpose", "test", "--hours", "0")
    review = run_scratch("clean", "experiments", "test")
    assert review["token"] is None, "A missing probe cannot authorise cleanup"
    assert review["blockers"] == ["Process inspection requires procfs"], review


def test_parent_root(checkout: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Normalize a relative root in both the creation report and storage."""
    main(
        [
            "create",
            "evidence",
            "gate",
            "--root",
            "../../project.scratch",
            "--purpose",
            "test",
        ],
        inputs=_inputs(checkout.parent / "proc"),
    )
    streams = capsys.readouterr()
    record = json.loads(streams.out)
    expected = checkout.parent / "project.scratch"
    directory = expected / "evidence/gate"
    report = {
        "sidecar": str(expected),
        "category": "evidence",
        "path": str(directory),
        "manifest": str(directory / "scratch.toml"),
        "retention": "evidence",
        "expires_at": "2026-01-03T00:00:00+00:00",
    }
    assert streams.out == json.dumps(report) + "\n", (
        "Print the complete creation report"
    )
    assert not streams.err, "Successful creation is quiet on stderr"
    assert record["sidecar"] == str(expected), "Report a normalized path"
    assert (expected / "evidence/gate/scratch.toml").is_file(), (
        "Write to the reported directory"
    )


def test_parser_failure(capsys: pytest.CaptureFixture[str]) -> None:
    """Cyclopts retains its own diagnostic and usage exit status."""
    with pytest.raises(SystemExit) as failure:
        main(["create", "experiments", "demo", "--unknown"])
    assert failure.value.code == _USAGE_ERROR, "Report invalid usage"
    assert "--unknown" in capsys.readouterr().err, "Identify the unsupported option"


@pytest.mark.parametrize("kind", ["file", "directory"])
def test_git_entry_migration(checkout: Path, refuse: _Refuse, kind: str) -> None:
    """Do not separate a checkout from its administrative entry."""
    entry = checkout.parent / "other/.git"
    entry.parent.mkdir()
    if kind == "file":
        entry.write_text("gitdir: ../administration\n")
    else:
        Repo.init(entry.parent).close()
    refuse(
        f"Git worktree registration at {entry}",
        "migrate",
        "evidence",
        "gate",
        str(entry),
        "--purpose",
        "test",
    )
    assert entry.exists(), "Keep the checkout connected"
