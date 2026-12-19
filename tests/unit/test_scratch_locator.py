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
