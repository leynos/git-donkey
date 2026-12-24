"""Check that long blocker lists are shortened the same way every time."""

import typing as typ
from pathlib import Path

import pytest

from git_donkey.scratch_blockers import Blocker, BlockerKind
from git_donkey.scratch_policy import Category, RetentionReason, TaskId
from git_donkey.scratch_render import _preview_report, explain
from git_donkey.scratch_review import Preview

_ROOT = Path("/task")
_LINES = 6
_LINKS = [Blocker(BlockerKind.UNSAFE, f"link{index:02}") for index in range(12)]


def test_five_paths_then_a_count_whatever_the_order() -> None:
    """The first five paths are chosen by name, not by observation order."""
    # A fixed permutation: neither sorted nor reversed.
    shuffled = [*_LINKS[1::2], *_LINKS[::2]]

    assert explain(_ROOT, shuffled) == [
        *(f"Unsafe entry or mount at /task/link{index:02}" for index in range(5)),
        "and 7 more unsafe entries or mounts",
    ], "List five paths and count the rest"


@pytest.mark.parametrize(
    ("kind", "rest"),
    [
        (BlockerKind.WORKTREE, "and 1 more Git worktree registration"),
        (
            BlockerKind.PUBLICATION,
            "and 1 more Git entry needing publication and working-state review",
        ),
        (BlockerKind.UNSAFE, "and 1 more unsafe entry or mount"),
    ],
)
def test_each_kind_of_path_is_counted_separately(kind: BlockerKind, rest: str) -> None:
    """One kind overflowing leaves the other kinds listed."""
    reasons = [Blocker(kind, f"p{index}") for index in range(6)]
    busy = Blocker(BlockerKind.PROCFS)

    lines = explain(_ROOT, [*reasons, busy])

    assert lines[5:] == [rest, "Process inspection requires procfs"], lines


def test_every_process_is_listed() -> None:
    """Each PID is needed for ``--reviewed-pid``, so none is left out."""
    reasons = [Blocker(BlockerKind.INCOMPLETE, str(pid)) for pid in (30, 4, 100)]
    reasons += [Blocker(BlockerKind.INCOMPLETE, str(pid)) for pid in range(200, 206)]

    lines = explain(_ROOT, reasons)

    assert len(lines) == len(reasons), "Do not shorten process identifiers"
    assert lines[0].endswith("PID 4"), "Order identifiers as numbers"
    assert lines[2].endswith("PID 100"), "Order identifiers as numbers"


def test_preview_reports_the_totals() -> None:
    """A shortened JSON list still says how many blockers there are."""
    preview = Preview(
        identifier=TaskId("cache/demo"),
        category=Category.CACHE,
        owner="tester",
        expires_at=None,
        reproducible=True,
        recoverable=False,
        reason=RetentionReason.EXPIRED,
        size=0,
        git_state=[],
        blockers=_LINKS,
        unclassified=[],
        token=None,
    )

    report = _preview_report(_ROOT, preview)

    assert (report["blockers_total"], report["git_state_total"]) == (12, 0), report
    assert len(typ.cast("list[str]", report["blockers"])) == _LINES, (
        "Five paths and the count"
    )


@pytest.mark.parametrize(
    ("names", "listed"),
    [
        (["10", "9", "2", "1", "100", "3"], ["1", "10", "100", "2", "3"]),
        (["b", "10", "a", "9", "B", "2", "a1"], ["10", "2", "9", "B", "a"]),
    ],
    ids=["numeric", "mixed"],
)
def test_path_names_are_ordered_as_text(names: list[str], listed: list[str]) -> None:
    """A path called ``10`` is a name, not a number."""
    reasons = [Blocker(BlockerKind.UNSAFE, name) for name in names]

    lines = explain(_ROOT, reasons)

    assert lines[:-1] == [
        f"Unsafe entry or mount at /task/{name}" for name in listed
    ], lines
    assert lines[-1].startswith(f"and {len(names) - len(listed)} more"), lines
