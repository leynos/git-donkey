"""Check the over-long path rule for any scanned identities and entry.

A path too long to read is judged by the entry's device and inode alone, so
only its ``stat`` is stubbed. The small ranges make exact matches and shared
devices common, and the examples pin each of the three outcomes.
"""

import types
import typing as typ
from pathlib import Path

from hypothesis import event, example, given
from hypothesis import strategies as st

from git_donkey import scratch_process as processes

_IDENTITY = st.tuples(st.integers(1, 3), st.integers(1, 4))


def _entry(identity: tuple[int, int]) -> Path:
    """Stand in for a ``/proc`` entry whose target has this identity."""
    device, inode = identity
    info = types.SimpleNamespace(st_dev=device, st_ino=inode)
    return typ.cast("Path", types.SimpleNamespace(stat=lambda: info))


def _expected(scanned: set[tuple[int, int]], candidate: tuple[int, int]) -> str:
    """State the outcome from the pairs, without the implementation."""
    if candidate in scanned:
        return "user"
    if scanned and all(device != candidate[0] for device, _ in scanned):
        return "ignored"
    return "undecided"


def _observed(scanned: set[tuple[int, int]], candidate: tuple[int, int]) -> str:
    """Name what the rule concludes about the candidate."""
    try:
        used = processes._uses_unnamed(_entry(candidate), scanned)
    except processes._UndecidedError:
        return "undecided"
    return "user" if used else "ignored"


@given(scanned=st.sets(_IDENTITY, max_size=6), candidate=_IDENTITY)
@example(scanned={(1, 1)}, candidate=(1, 1))
@example(scanned={(1, 1)}, candidate=(2, 1))
@example(scanned={(1, 1)}, candidate=(1, 2))
@example(scanned=set(), candidate=(1, 1))
def test_identity_alone_decides_as_far_as_it_can(
    scanned: set[tuple[int, int]], candidate: tuple[int, int]
) -> None:
    """A match uses the task, an unscanned device does not, else undecided."""
    expected = _expected(scanned, candidate)
    event(expected)

    assert _observed(scanned, candidate) == expected, (scanned, candidate)
