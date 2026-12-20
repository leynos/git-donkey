"""Verify checkout injection at the Cyclopts composition boundary.

Exercise git_donkey.scratch.main with a supplied locator, clock, owner and
inventory query. These tests can run independently of a live checkout, the
system clock and the login identity.

They isolate the wiring in git_donkey/scratch.py and complement the command
scenarios in tests/integration/test_git_scratch.py.
"""

import datetime as dt
import json
import os
import tomllib
from pathlib import Path

import pytest

from git_donkey import scratch
from git_donkey.scratch_inventory import Reader
from git_donkey.scratch_review import Inventory


@pytest.mark.parametrize("command", ["create", "migrate"])
def test_checkout_locator(
    command: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One checkout observation determines both root and provenance."""
    supplied = tmp_path / "chosen"
    supplied.mkdir()
    monkeypatch.setenv("WORKTREE_PATH", str(tmp_path / "missing"))
    calls: list[Path] = []

    def locate() -> Path:
        """Reject a second checkout read during the same command."""
        assert not calls, "Resolve the checkout once"
        calls.append(supplied)
        return supplied

    procfs = tmp_path / "proc"
    (procfs / "self/fd").mkdir(parents=True)
    (procfs / "self/mountinfo").touch()
    inputs = scratch.Inputs(
        dt.datetime(2026, 1, 1, tzinfo=dt.UTC), procfs, "operator", os.getuid()
    )
    args = [command, "evidence", "gate"]
    if command == "migrate":
        source = tmp_path / "report"
        source.touch()
        args.append(str(source))
    scratch.main([*args, "--purpose", "test"], locate=locate, inputs=inputs)
    assert calls == [supplied], "Use the supplied locator"
    path = tmp_path / "chosen.scratch/evidence/gate/scratch.toml"
    record = tomllib.loads(path.read_text())
    assert record["source_repository"] == str(supplied), "Keep the same origin"
    streams = capsys.readouterr()
    assert not streams.err, "Report no errors"
    assert json.loads(streams.out)["manifest"] == str(path), "Report the installed path"


def test_injected_expiry(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Derive the UTC deadline exclusively from the supplied inputs."""
    start = dt.datetime(2026, 12, 31, 23, tzinfo=dt.UTC)
    inputs = scratch.Inputs(start, tmp_path / "proc", "operator", os.getuid())
    sidecar = tmp_path / "data"
    scratch.main(
        ["create", "evidence", "gate", "--purpose", "test", "--root", str(sidecar)],
        locate=lambda: tmp_path,
        inputs=inputs,
    )
    result = json.loads(capsys.readouterr().out)
    assert dt.datetime.fromisoformat(result["expires_at"]) - start == dt.timedelta(
        days=2
    ), "Use the supplied time"
    record = tomllib.loads(Path(result["manifest"]).read_text(encoding="utf-8"))
    assert record["owner"] == inputs.owner, "Use the supplied owner"


def test_injected_inventory(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The inventory command can project a virtual directory listing."""
    missing = tmp_path / "unmounted"
    scratch.main(
        ["inventory", str(missing)], inventory=lambda path: {str(path): "file"}
    )
    assert capsys.readouterr().out == json.dumps({str(missing): "file"}) + "\n", (
        "Print the query result"
    )


def test_clean_composition(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Use a simulated inventory and withdrawal through the Cyclopts boundary."""
    root = tmp_path / "repo"
    proc = tmp_path / "proc"
    (proc / "self/fd").mkdir(parents=True)
    (proc / "self/mountinfo").touch()
    inputs = scratch.Inputs(
        dt.datetime(2026, 1, 1, tzinfo=dt.UTC), proc, "operator", os.getuid()
    )
    scratch.main(
        ["create", "experiments", "demo", "--purpose", "probe", "--hours", "0"],
        locate=lambda: root,
        inputs=inputs,
    )
    capsys.readouterr()
    removed: list[Path] = []
    events: list[str] = []
    scans: list[Path] = []

    def scan(path: Path, _now: dt.datetime, _reader: Reader) -> Inventory:
        """Supply in-memory inventory observations."""
        scans.append(path)
        return Inventory()

    scratch.main(
        ["clean", "experiments", "demo", "--confirm", "allowed"],
        locate=lambda: root,
        inputs=inputs,
        scan=scan,
        withdraw=lambda path, *_: removed.append(path),
        event=lambda _, state: events.append(state),
        confirmation=lambda *_: "allowed",
    )
    sidecar = tmp_path / "repo.scratch"
    assert scans == [sidecar, sidecar], "Observe before and after the withdrawal"
    assert removed == [sidecar / "experiments/demo"], "Withdraw the selected task"
    assert events == ["eligible", "removed"], "Record both decisions"
    assert json.loads(capsys.readouterr().out)["removed"] == str(removed[0]), (
        "Print the receipt"
    )


def test_preserve_confirmation_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A changed path after review cannot mask a stale confirmation."""
    proc = tmp_path / "proc"
    (proc / "self/fd").mkdir(parents=True)
    (proc / "self/mountinfo").touch()
    inputs = scratch.Inputs(
        dt.datetime(2026, 1, 1, tzinfo=dt.UTC), proc, "operator", os.getuid()
    )
    subject = ["experiments", "demo", "--root", str(tmp_path / "sidecar")]
    scratch.main(
        ["create", *subject, "--purpose", "probe", "--hours", "0"], inputs=inputs
    )
    capsys.readouterr()

    def change(path: Path, _digest: str) -> str:
        """Redirect the name once review has captured the task."""
        path.symlink_to(path.rename(tmp_path / "saved"))
        return "current"

    with pytest.raises(SystemExit) as failure:
        scratch.main(
            ["clean", *subject, "--confirm", "stale"],
            inputs=inputs,
            confirmation=change,
        )
    captured = capsys.readouterr()
    assert failure.value.code == 1, "Report an operational refusal"
    assert not captured.out, "Do not emit a receipt"
    expected = {"error": "Blocked or changed candidate", "error_kind": "refusal"}
    assert captured.err == json.dumps(expected) + "\n", "Emit exactly one diagnostic"


def test_update_live_descriptors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ignore only the transaction's handle, keeping real descriptor and cwd users."""
    proc = tmp_path / "proc"
    proc.mkdir()
    for entry in ("self", str(os.getpid())):
        (proc / entry).symlink_to("/proc/self")
    inputs = scratch.Inputs(
        dt.datetime(2026, 1, 1, tzinfo=dt.UTC), proc, "operator", os.getuid()
    )
    sidecar = tmp_path / "sidecar"
    subject = ["active", "demo", "--root", str(sidecar)]
    scratch.main(["create", *subject, "--purpose", "probe"], inputs=inputs)
    capsys.readouterr()
    path = sidecar / "active/demo"
    update = ["update", *subject, "--purpose", "changed"]
    scratch.main(update, inputs=inputs)
    assert json.loads(capsys.readouterr().out)["path"] == str(path), (
        "Allow an idle edit"
    )
    promote = [*update, "--to", "evidence"]

    def refuse() -> None:
        """Check that the current process still counts as a genuine user."""
        with pytest.raises(SystemExit) as failure:
            scratch.main(promote, inputs=inputs)
        assert failure.value.code == 1, "Refuse a busy promotion"
        expected = {
            "error": f"Process {os.getpid()} uses {path}",
            "error_kind": "refusal",
        }
        assert capsys.readouterr().err == json.dumps(expected) + "\n", (
            "Keep activity visible"
        )

    with (path / "scratch.toml").open("rb"):
        refuse()
    with monkeypatch.context() as changes:
        changes.chdir(path)
        refuse()
    scratch.main(promote, inputs=inputs)
    assert (sidecar / "evidence/demo/scratch.toml").is_file(), "Allow idle promotion"
