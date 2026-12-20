"""Generated interval contracts for landed paths and unrelated child work.

Gate 7 must spot ambiguous reapplications even when unrelated edits prevent
a whole-tree match. Compare the patch classifier with an independent model
of two landed paths, varying mapping order and the unrelated path. The real
Git restoration suite separately checks how those decisions affect verdicts.
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from git_donkey.wheresat_patches import _ambiguous_matches
from git_donkey.wheresat_records import PathChange

_AFTER = ("100644", "1" * 40)
_BEFORE = ("100644", "0" * 40)
_STATES = (_AFTER, _BEFORE, ("100644", "2" * 40), None)
_PATHS = ("first.txt", "second.txt", "child.txt")
_LANDING = {path: PathChange(before=_BEFORE, after=_AFTER) for path in _PATHS[:2]}


def _expected_returns(sequence: list[tuple[int, int, int]], position: int) -> set[str]:
    """Model each path independently from its sequence of complete text states."""
    interval: list[int] = []
    expected: set[str] = set()
    for index, snapshot in enumerate(sequence):
        value = snapshot[position]
        if value:
            interval.append(value)
            continue
        if len(set(interval)) > 1 or 1 in interval:
            expected.add(str(index))
        interval = []
    return expected


def _prefix_changes(snapshot: tuple[int, int, int]) -> dict[str, PathChange]:
    """Render a cumulative diff from the initial landed states."""
    return {
        path: PathChange(before=_AFTER, after=_STATES[value])
        for path, value in zip(_PATHS, snapshot, strict=True)
        if value
    }


@settings(deadline=None)
@given(
    st.lists(
        st.tuples(st.integers(0, 3), st.integers(0, 3), st.integers(0, 3)), max_size=30
    )
)
def test_multiple_paths_follow_independent_restoration_intervals(
    sequence: list[tuple[int, int, int]],
) -> None:
    """Path order and unrelated work preserve exactly the modelled return commits."""
    commits = tuple(str(index) for index in range(len(sequence)))
    prefixes = tuple(_prefix_changes(snapshot) for snapshot in sequence)
    expected = _expected_returns(sequence, 0) | _expected_returns(sequence, 1)
    wanted = tuple(commit for commit in commits if commit in expected)

    assert _ambiguous_matches(commits, prefixes, _LANDING) == wanted, sequence
    reversed_paths = tuple(dict(reversed(tuple(prefix.items()))) for prefix in prefixes)
    assert _ambiguous_matches(commits, reversed_paths, _LANDING) == wanted, sequence
    without_child = tuple(
        {path: change for path, change in prefix.items() if path != "child.txt"}
        for prefix in prefixes
    )
    assert _ambiguous_matches(commits, without_child, _LANDING) == wanted, sequence
