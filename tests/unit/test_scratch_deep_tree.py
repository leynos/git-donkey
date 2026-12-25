"""Check that the deep trees used by tests are removed when a holder fails."""

from pathlib import Path

import pytest

from tests.unit.scratch_deep_tree import NAME, holding, make_deep, remove_deep


def test_a_failed_descent_is_cleaned_up(tmp_path: Path) -> None:
    """A directory made but never entered is removed with the rest."""
    with (
        pytest.raises(AssertionError, match="could not make its tree"),
        holding(tmp_path, "cwd", fault="chdir"),
    ):
        pytest.fail("a holder that failed must not be handed over")

    assert not list(tmp_path.iterdir()), "nothing may be left behind"


@pytest.mark.parametrize("kind", ["cwd", "fd"])
def test_a_holder_that_does_not_end_is_killed_and_cleaned_up(
    tmp_path: Path, kind: str
) -> None:
    """The parent removes the tree that its killed child could not."""
    with (
        pytest.raises(AssertionError, match="must remove what it made"),
        holding(tmp_path, kind, fault="hang", timeout=1) as holder,
    ):
        assert (tmp_path / NAME).is_dir(), "the tree exists while it is held"

    assert not Path(f"/proc/{holder.pid}").exists(), "the holder must be gone"
    assert not list(tmp_path.iterdir()), "nothing may be left behind"


def test_a_tree_made_here_is_removed_by_descriptor(tmp_path: Path) -> None:
    """Both helpers work below a path that cannot be spelt in full."""
    make_deep(tmp_path)
    remove_deep(tmp_path)

    assert not list(tmp_path.iterdir()), "nothing may be left behind"
