"""Verify checkout injection at the Cyclopts composition boundary."""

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
    monkeypatch.setattr(scratch, "_process_context", lambda: (procfs, os.getuid()))
    args = [command, "evidence", "gate"]
    if command == "migrate":
        source = tmp_path / "report"
        source.touch()
        args.append(str(source))
    scratch.main([*args, "--purpose", "test"], locate=locate)
    assert calls == [supplied], "Use the supplied locator"
    path = tmp_path / "chosen.scratch/evidence/gate/scratch.toml"
    record = tomllib.loads(path.read_text())
    assert record["source_repository"] == str(supplied), "Keep the same origin"
    streams = capsys.readouterr()
    assert not streams.err, "Report no errors"
    assert json.loads(streams.out)["manifest"] == str(path), "Report the installed path"
