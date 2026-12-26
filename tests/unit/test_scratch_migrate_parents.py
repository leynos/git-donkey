"""Migrate a source named with ``..`` without letting it hide a link.

Each case runs ``git scratch migrate`` from a checkout named ``repo`` against
loose files beside it, with an empty process table.
"""

import datetime as dt
import json
import os
import tomllib
from pathlib import Path

import pytest

from git_donkey.scratch import Inputs, main


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Stand in a checkout that has a loose file and a directory beside it."""
    path = tmp_path.resolve() / "repo"
    (path / "sub").mkdir(parents=True)
    (path.parent / "loose.log").write_text("kept", encoding="utf-8")
    (path.parent / "other/inner").mkdir(parents=True)
    (path.parent / "repo.scratch").mkdir()
    procfs = path.parent / "proc"
    (procfs / "self/fd").mkdir(parents=True)
    (procfs / "self/mountinfo").touch()
    monkeypatch.chdir(path)
    return path


def _migrate(checkout: Path, source: str) -> None:
    """Migrate ``source``, spelt as an operator would, into one task."""
    procfs = checkout.parent / "proc"
    inputs = Inputs(dt.datetime.now(dt.UTC), procfs, "session", os.getuid())
    main(
        ["migrate", "evidence", "moved", source, "--purpose", "p"],
        inputs=inputs,
        locate=lambda: checkout,
    )


def _task(checkout: Path) -> Path:
    """Return where the migrated task belongs."""
    return checkout.with_name(f"{checkout.name}.scratch") / "evidence" / "moved"


@pytest.mark.parametrize(
    "source",
    [
        "../loose.log",
        "sub/../../loose.log",
        "{parent}/other/../loose.log",
        "../repo.scratch/../loose.log",
    ],
)
def test_parents_are_collapsed(checkout: Path, source: str) -> None:
    """A source with ``..`` and no link moves from its collapsed path."""
    _migrate(checkout, source.format(parent=checkout.parent))

    moved = _task(checkout) / "loose.log"
    assert moved.read_text(encoding="utf-8") == "kept", "the file must move"
    assert not (checkout.parent / "loose.log").exists(), "nothing stays behind"


def test_the_payload_is_named_from_the_collapsed_path(checkout: Path) -> None:
    """A source that ends in ``..`` keeps its directory's own name."""
    _migrate(checkout, "../other/inner/..")

    assert (_task(checkout) / "other" / "inner").is_dir(), "move ``other`` intact"
    assert not (checkout.parent / "other").exists(), "nothing stays behind"


def test_the_manifest_records_the_repository_and_no_source(checkout: Path) -> None:
    """A source named through ``..`` leaves no trace of its path behind."""
    _migrate(checkout, "../other/../loose.log")

    manifest = tomllib.loads(
        (_task(checkout) / "scratch.toml").read_text(encoding="utf-8")
    )

    assert manifest["source_repository"] == str(checkout), manifest
    recorded = [str(value) for value in manifest.values()]
    assert not [value for value in recorded if "loose.log" in value], manifest


def test_inventory_follows_links_as_linux_does(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``alias/..`` is the link target's parent, listed as it was spelt."""
    beside = checkout.parent
    (beside / "other/beyond.log").touch()
    (beside / "alias").symlink_to(beside / "other/inner")
    given = f"{beside}/alias/.."

    main(["inventory", given])

    assert json.loads(capsys.readouterr().out) == {
        f"{given}/beyond.log": "file",
        f"{given}/inner": "directory",
    }, "the lexical reading would list what lies beside the checkout"


def _refusal(
    capsys: pytest.CaptureFixture[str], checkout: Path, source: str
) -> dict[str, str]:
    """Return the refusal for a source that must leave everything in place."""
    before = sorted(checkout.parent.rglob("*"))
    with pytest.raises(SystemExit):
        _migrate(checkout, source)

    assert sorted(checkout.parent.rglob("*")) == before, "nothing may change"
    return json.loads(capsys.readouterr().err)


@pytest.mark.parametrize(
    "source",
    [
        "../alias/loose.log",
        "../alias/../loose.log",
        "../alias/../../{name}/loose.log",
        "../linked.log",
        "../other/../linked.log",
    ],
)
def test_a_link_is_refused_before_parents_are_collapsed(
    checkout: Path, source: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """``alias/..`` cannot hide the link that the path goes through."""
    (checkout.parent / "alias").symlink_to(checkout.parent / "other")
    (checkout.parent / "linked.log").symlink_to("loose.log")

    refusal = _refusal(capsys, checkout, source.format(name=checkout.parent.name))

    assert refusal["error_kind"] == "refusal", refusal
    assert refusal["error"].startswith("Refusing redirected path "), refusal


@pytest.mark.parametrize(
    "source", ["../missing/../loose.log", "../loose.log/../loose.log"]
)
def test_parents_of_what_is_not_a_directory_are_not_collapsed(
    checkout: Path, source: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """A path that Linux cannot follow does not name its collapsed spelling."""
    refusal = _refusal(capsys, checkout, source)

    assert refusal["error_kind"] == "io", refusal


@pytest.mark.parametrize(
    "source", ["../missing/../loose.log", "../loose.log/../loose.log", "../linked.log"]
)
def test_a_refused_source_creates_no_sidecar(
    checkout: Path, source: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """The source is judged before anything is made for it."""
    (checkout.parent / "linked.log").symlink_to("loose.log")
    sidecar = checkout.with_name("repo.scratch")
    sidecar.rmdir()

    _refusal(capsys, checkout, source)

    assert not sidecar.exists(), "a refusal must not create the sidecar"


def test_the_sidecar_is_found_behind_parents(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The overlap check judges the collapsed path."""
    kept = checkout.with_name("repo.scratch") / "kept"
    kept.mkdir(parents=True)

    refusal = _refusal(capsys, checkout, "../other/../repo.scratch/kept")

    assert refusal["error_kind"] == "refusal", refusal
    assert "redirected" not in refusal["error"], refusal
