"""Exercise the Cyclopts boundary against real sidecars.

Invoke the scratch command from a nested directory in a temporary Git checkout.
Check the JSON reports against the manifests, payloads and migration sources
that survive each operation.
"""

import collections.abc as cabc
import datetime as dt
import json
import os
import re
import tomllib
import typing as typ
from pathlib import Path

import pytest
import tomli_w
from git import GitError, Repo
from syrupy.assertion import SnapshotAssertion

from git_donkey import scratch
from git_donkey.scratch import main


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Start in a subdirectory so placement must use Git discovery."""
    monkeypatch.setattr(scratch.getpass, "getuser", lambda: "tester")
    monkeypatch.delenv("WORKTREE_PATH", raising=False)
    procfs = tmp_path / "proc"
    (procfs / "self/fd").mkdir(parents=True)
    (procfs / "self/mountinfo").touch()
    monkeypatch.setattr(scratch, "_process_context", lambda: (procfs, os.getuid()))
    repo = tmp_path / "checkout"
    Repo.init(repo).close()
    nested = repo / "src"
    nested.mkdir()
    monkeypatch.chdir(nested)
    return tmp_path / "checkout.scratch"


type _Run = cabc.Callable[..., dict[str, typ.Any]]


@pytest.fixture
def run_scratch(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, snapshot: SnapshotAssertion
) -> _Run:
    """Compare each complete JSON line with its independent command snapshot."""

    def run(*args: str) -> dict[str, typ.Any]:
        """Check the wire format before exposing the report to the scenario."""
        main(list(args))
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


def _refuse(
    capsys: pytest.CaptureFixture[str], reason: str, *args: str, kind: str = "refusal"
) -> None:
    """Distinguish workflow refusals from parser failures and missing arguments."""
    with pytest.raises(SystemExit) as failure:
        main(list(args))
    assert failure.value.code == 1, "The workflow must reject the request"
    result = capsys.readouterr()
    assert not result.out, "No success report should accompany an error"
    expected = {"error": reason, "error_kind": kind}
    assert result.err == json.dumps(expected) + "\n", "Complete failure diagnostic"


def test_creation_and_promotion(
    checkout: Path, capsys: pytest.CaptureFixture[str], run_scratch: _Run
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
    _refuse(
        capsys,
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
    checkout: Path, capsys: pytest.CaptureFixture[str], run_scratch: _Run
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
    _refuse(
        capsys, "Blocked or changed candidate: []", *args, "--confirm", preview["token"]
    )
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


def test_refuse_redirected_category(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Do not write a manifest through a symlink."""
    checkout.mkdir()
    (checkout / "active").symlink_to(checkout.parent)
    _refuse(
        capsys,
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
    checkout: Path, capsys: pytest.CaptureFixture[str], run_scratch: _Run
) -> None:
    """A confirmation cannot bypass the default retention period."""
    run_scratch("create", "experiments", "live", "--purpose", "test")
    args = ["clean", "experiments", "live"]
    review = run_scratch(*args)
    assert review["token"] is None, "A live experiment cannot be released"
    assert "unexpired" in review["blockers"], "The preview must explain retention"
    _refuse(
        capsys,
        "Blocked or changed candidate: ['unexpired']",
        *args,
        "--confirm",
        "unreviewed",
    )
    assert (checkout / "experiments/live").is_dir(), "Keep the live experiment"


def test_unique_cache_data(
    checkout: Path, capsys: pytest.CaptureFixture[str], run_scratch: _Run
) -> None:
    """Even immediately expired caches require reproducibility at creation."""
    args = ["create", "cache", "unique", "--purpose", "test", "--hours", "0"]
    _refuse(capsys, "Cache data must be reproducible", *args, "--no-reproducible")
    task = checkout / "cache/unique"
    assert not task.exists(), "Invalid cache creation must fail before writing"
    run_scratch(*args, "--reproducible")
    manifest = task / "scratch.toml"
    data = tomllib.loads(manifest.read_text())
    data["reproducible"] = False
    manifest.write_text(tomli_w.dumps(data))
    audit = run_scratch("audit")
    assert str(task) in audit["unclassified"], "Reject externally corrupted caches"
    _refuse(capsys, "Cache data must be reproducible", "clean", "cache", "unique")
    assert manifest.exists(), "Do not remove the invalid cache"


def test_recovery_downgrade(
    checkout: Path, capsys: pytest.CaptureFixture[str], run_scratch: _Run
) -> None:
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
    _refuse(
        capsys,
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


def test_migration_with_symlink(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Never import an external reference nested inside a source directory."""
    source = checkout.parent / "payload"
    source.mkdir()
    link = source / "link"
    link.symlink_to(checkout.parent)
    _refuse(
        capsys,
        str([f"Unsafe entry or mount at {link}"]),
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
    checkout: Path, capsys: pytest.CaptureFixture[str], reason: str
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
    _refuse(
        capsys,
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


def test_negative_lifetime(checkout: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Reject negative lifetimes before allocating the task."""
    _refuse(
        capsys,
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


def test_overflow(checkout: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Distinguish an out-of-range lifetime from malformed input."""
    _refuse(
        capsys,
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


def test_incomplete_process_review(
    checkout: Path, run_scratch: _Run, monkeypatch: pytest.MonkeyPatch
) -> None:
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

    monkeypatch.setattr(
        scratch, "_process_context", lambda: (DeniedProc(proc.parent), os.getuid())
    )
    run_scratch("create", "experiments", "demo", "--purpose", "try", "--hours", "0")
    args = ["clean", "experiments", "demo"]
    report = run_scratch(*args)
    assert report["token"] is None, report
    assert "124" in str(report["blockers"]), report
    assert run_scratch(*args, "--reviewed-pid", "124")["token"], (
        "Allow a reviewed inspection gap"
    )
    (proc / "cwd").symlink_to(checkout / "experiments/demo")
    assert run_scratch(*args, "--reviewed-pid", "124")["token"] is None, (
        "Known activity always blocks"
    )


def test_identity_projection(
    checkout: Path, capsys: pytest.CaptureFixture[str], run_scratch: _Run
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
    _refuse(
        capsys,
        "Blocked or changed candidate: []",
        "clean",
        *args,
        "--root",
        str(other),
        "--confirm",
        preview["token"],
    )
    result = run_scratch("clean", *args, "--confirm", preview["token"])
    assert result["removed"] == preview["path"], "Identify the confirmed deletion"


@pytest.mark.parametrize(
    ("failure", "kind"),
    [(PermissionError("read denied"), "io"), (GitError("checkout unavailable"), "git")],
)
def test_failure_stream(
    failure: Exception,
    kind: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Classify operational errors separately from policy refusals."""

    def fail() -> typ.Never:
        """Fail at checkout discovery before any side effects."""
        raise failure

    monkeypatch.setattr(scratch, "_checkout", fail)
    _refuse(capsys, str(failure), "audit", kind=kind)


def test_missing_procfs(checkout: Path, run_scratch: _Run) -> None:
    """Fail closed when the process table is unavailable."""
    (checkout.parent / "proc/self/fd").rmdir()
    run_scratch("create", "experiments", "test", "--purpose", "test", "--hours", "0")
    review = run_scratch("clean", "experiments", "test")
    assert review["token"] is None, "A missing probe cannot authorise cleanup"
    assert review["blockers"] == ["Process inspection requires procfs"], review
