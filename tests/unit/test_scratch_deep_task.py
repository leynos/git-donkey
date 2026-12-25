"""Refuse a task or source holding paths too long to inspect, changing nothing.

The tree itself passes 4,095 bytes here, so the walk fails before any process
is looked at. ``clean``, ``update --to`` and ``migrate`` must then leave the
task or source, its manifest and the sidecar as they were.
"""

import collections.abc as cabc
import datetime as dt
import json
import os
import stat
from pathlib import Path

import pytest

from git_donkey.scratch import Inputs, main
from tests.unit.scratch_deep_tree import make_deep, remove_deep


def _scratch(checkout: Path, *tokens: str, hours_later: int = 0) -> None:
    """Run one ``git scratch`` command with an empty process table."""
    now = dt.datetime.now(dt.UTC) + dt.timedelta(hours=hours_later)
    procfs = checkout.parent / "proc"
    inputs = Inputs(now, procfs, "session", os.getuid())
    main(list(tokens), inputs=inputs, locate=lambda: checkout)


def _snapshot(top: Path) -> dict[str, tuple[int, bytes]]:
    """Record every name, mode and file content, walking by descriptor."""
    seen = {}
    for directory, directories, files, handle in os.fwalk(top):
        for name in [*directories, *files]:
            mode = os.stat(name, dir_fd=handle, follow_symlinks=False).st_mode
            content = b""
            if stat.S_ISREG(mode):
                with os.fdopen(os.open(name, os.O_RDONLY, dir_fd=handle), "rb") as f:
                    content = f.read()
            seen[str(Path(directory) / name)] = (mode, content)
    return seen


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """Return a checkout path whose sidecar holds one experiment."""
    path = tmp_path / "repo"
    path.mkdir()
    procfs = tmp_path / "proc"
    (procfs / "self/fd").mkdir(parents=True)
    (procfs / "self/mountinfo").touch()
    _scratch(path, "create", "experiments", "probe", "--purpose", "p")
    return path


@pytest.fixture
def deepen() -> cabc.Iterator[cabc.Callable[[Path], None]]:
    """Put a deep tree below a directory, and remove it after the test."""
    made = []

    def _deepen(base: Path) -> None:
        """Make the tree and note it for removal."""
        made.append(base)
        make_deep(base)

    yield _deepen
    for base in made:
        remove_deep(base)


def _task(checkout: Path) -> Path:
    """Return the experiment's directory."""
    return checkout.with_name(f"{checkout.name}.scratch") / "experiments" / "probe"


def _refused(
    capsys: pytest.CaptureFixture[str],
    checkout: Path,
    *tokens: str,
    hours_later: int = 0,
) -> None:
    """Run a command that must fail on the deep path and change nothing."""
    before = _snapshot(checkout.parent)
    capsys.readouterr()
    with pytest.raises(SystemExit) as stopped:
        _scratch(checkout, *tokens, hours_later=hours_later)
    printed = capsys.readouterr()

    assert stopped.value.code, "the command must fail"
    assert not printed.out, "nothing may be offered for confirmation"
    refusal = json.loads(printed.err)
    assert refusal["error_kind"] == "io", "the walk itself failed"
    assert "File name too long" in refusal["error"], "the problem must be named"
    assert _snapshot(checkout.parent) == before, "nothing may change"


def test_clean_leaves_a_deep_task(
    checkout: Path,
    deepen: cabc.Callable[[Path], None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A preview of a deep task fails."""
    deepen(_task(checkout))
    _refused(capsys, checkout, "clean", "experiments", "probe")


def test_confirmation_leaves_a_task_that_grew_deep(
    checkout: Path,
    deepen: cabc.Callable[[Path], None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A token from before the tree grew removes nothing."""
    clean = ("clean", "experiments", "probe")
    capsys.readouterr()
    _scratch(checkout, *clean, hours_later=100)
    token = json.loads(capsys.readouterr().out)["token"]
    deepen(_task(checkout))
    _refused(capsys, checkout, *clean, "--confirm", token, hours_later=100)


def test_promotion_leaves_a_deep_task(
    checkout: Path,
    deepen: cabc.Callable[[Path], None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A deep task stays in its category with its manifest."""
    deepen(_task(checkout))
    update = ("update", "experiments", "probe", "--to", "evidence")
    _refused(capsys, checkout, *update)


def test_migration_leaves_a_deep_source(
    checkout: Path,
    deepen: cabc.Callable[[Path], None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A deep source stays where it was and no task is begun for it."""
    source = checkout.parent / "source"
    source.mkdir()
    deepen(source)
    migrate = ("migrate", "experiments", "moved", str(source), "--purpose", "p")
    _refused(capsys, checkout, *migrate)
