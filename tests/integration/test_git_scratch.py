"""Exercise the Cyclopts boundary against real sidecars."""

import datetime as dt
import json
import tomllib
import typing as typ
from pathlib import Path

import pytest
from git import Repo

from git_donkey.scratch import main


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Start in a subdirectory so placement must use Git discovery."""
    repo = tmp_path / "checkout"
    Repo.init(repo).close()
    nested = repo / "src"
    nested.mkdir()
    monkeypatch.chdir(nested)
    return tmp_path / "checkout.scratch"


def _run(capsys: pytest.CaptureFixture[str], *args: str) -> dict[str, typ.Any]:
    """Parse the single machine-readable result."""
    main(list(args))
    return json.loads(capsys.readouterr().out)


def test_creation_and_promotion(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Keep provenance and payload together when promoting an experiment."""
    result = _run(
        capsys, "create", "experiments", "demo", "--purpose", "try", "--pr", "42"
    )
    path = checkout / "experiments/demo"
    data = tomllib.loads((path / "scratch.toml").read_text())
    expiry = dt.datetime.fromisoformat(result["expires_at"])
    assert expiry - dt.datetime.fromisoformat(data["created_at"]) == dt.timedelta(
        days=2
    ), "expiry must be 48 hours after creation"
    (path / "patch").touch()
    _run(
        capsys,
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
    review = _run(capsys, "clean", "recovery", "demo")
    with pytest.raises(SystemExit, match="1"):
        main(["clean", "recovery", "demo", "--confirm", review["token"]])
    assert promoted.exists(), "ordinary confirmation cannot remove recovery data"
    _run(
        capsys,
        "clean",
        "recovery",
        "demo",
        "--confirm",
        review["token"],
        "--authorize-recovery",
    )
    assert not promoted.exists(), "exact authorization releases a reviewed item"


def test_preview_is_bound_to_contents(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Reject changed contents and unclassified neighbours."""
    args = ["clean", "cache", "demo"]
    _run(
        capsys,
        "create",
        "cache",
        "demo",
        "--purpose",
        "build",
        "--reproducible",
        "--hours",
        "0",
    )
    preview = _run(capsys, *args)
    task = checkout / "cache/demo"
    (task / "extra").touch()
    with pytest.raises(SystemExit, match="1"):
        main([*args, "--confirm", preview["token"]])
    (checkout / "loose").touch()
    assert _run(capsys, "audit")["unclassified"], "loose data must be visible"
    assert not _run(capsys, *args)["token"], "loose data blocks authorization"
    assert task.exists(), "stale confirmation must preserve the task"


def test_migration(checkout: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Move an ordinary file only after explicit classification."""
    source = checkout.parent / "report"
    source.touch()
    assert _run(capsys, "inventory", str(source.parent))[str(source)] == "file", (
        "flat inventory classifies files"
    )
    _run(capsys, "migrate", "evidence", "gate", str(source), "--purpose", "log")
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
    with pytest.raises(SystemExit, match="1"):
        main(["create", "active", "escape", "--purpose", "test"])
    assert not (checkout.parent / "escape").exists(), (
        "category must stay inside the sidecar"
    )
