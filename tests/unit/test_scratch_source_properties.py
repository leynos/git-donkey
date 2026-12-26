"""Check which migration sources are accepted, for any mix of components.

A fixed tree holds directories, regular files and links. Paths are drawn from
its names, ``..`` and missing components, then judged by walking the written
path with ``lstat``. ``pathlib`` drops ``.`` before either side sees it.
"""

import os
import stat
from pathlib import Path

import pytest
from hypothesis import event, example, given
from hypothesis import strategies as st

from git_donkey.scratch_runtime import validated_source

# Longest drawn path, and the depth that keeps its ``..`` inside the tree.
_LENGTH = 6
_PARTS = st.lists(
    st.sampled_from([
        "dir",
        "sub",
        "file",
        ".",
        "..",
        "alias",
        "linked",
        "dangling",
        "missing",
    ]),
    min_size=1,
    max_size=_LENGTH,
)


@pytest.fixture(scope="module")
def start(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Return the directory that drawn paths start in."""
    top = tmp_path_factory.mktemp("sources").resolve()
    directory = top.joinpath(*["level"] * _LENGTH)
    (directory / "dir/sub").mkdir(parents=True)
    for name in ("file", "dir/file", "dir/sub/file"):
        (directory / name).touch()
    (directory / "alias").symlink_to("dir")
    (directory / "linked").symlink_to("file")
    (directory / "dangling").symlink_to("missing")
    (directory / "dir/alias").symlink_to("sub")
    return directory


def _reachable_without_links(written: Path) -> bool:
    """Tell whether every written prefix exists and none of them is a link."""
    prefix = Path(written.anchor)
    for part in written.parts[1:]:
        prefix /= part
        try:
            mode = prefix.lstat().st_mode
        except OSError:
            return False
        if stat.S_ISLNK(mode):
            return False
    return True


def _listing(directory: Path) -> list[tuple[str, int]]:
    """Record the names and modes below a directory."""
    return sorted((str(path), path.lstat().st_mode) for path in directory.rglob("*"))


@given(parts=_PARTS)
@example(parts=["alias", "..", "file"])
@example(parts=["missing", "..", "file"])
@example(parts=["file", "..", "file"])
@example(parts=["dir", "sub", ".."])
def test_a_source_is_accepted_only_as_written(start: Path, parts: list[str]) -> None:
    """Accept what exists with no link on the way, and collapse its ``..``."""
    written = start.joinpath(*parts)
    expected = _reachable_without_links(written)
    event("accepted" if expected else "refused")
    before = _listing(start)

    try:
        accepted = validated_source(written)
    except (ValueError, OSError):
        assert not expected, f"{written} must be accepted"
    else:
        assert expected, f"{written} must be refused"
        assert accepted == Path(os.path.normpath(written.absolute())), written
    assert _listing(start) == before, "checking a source changes nothing"
