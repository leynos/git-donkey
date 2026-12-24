"""Check the shortened blocker lists for any blockers in any order.

Kinds are listed in the order each was first observed, so the order of the
input is irrelevant only within a kind, which is how it is asserted here.
"""

from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from git_donkey.scratch_blockers import Blocker, BlockerKind
from git_donkey.scratch_policy import Category, RetentionReason, TaskId
from git_donkey.scratch_render import _preview_report, explain
from git_donkey.scratch_review import Preview

_ROOT = Path("/task")
_LISTED = 5
_PATH_KINDS = (BlockerKind.WORKTREE, BlockerKind.PUBLICATION, BlockerKind.UNSAFE)
_PID_KINDS = (BlockerKind.PROCESS, BlockerKind.INCOMPLETE)
_NAMES = st.text(st.sampled_from("aB019 ._"), min_size=1, max_size=4)


def _blockers(kind: BlockerKind) -> st.SearchStrategy[Blocker]:
    """Generate one kind with the references it can carry."""
    if kind in _PID_KINDS:
        references = st.integers(1, 99_999).map(str)
    elif kind in _PATH_KINDS:
        references = _NAMES
    else:
        references = st.just("unexpired" if kind is BlockerKind.RETENTION else "")
    return references.map(lambda reference: Blocker(kind, reference))


_REASONS = st.lists(st.sampled_from(BlockerKind).flatmap(_blockers), max_size=40)


def _expected(kind: BlockerKind, group: list[Blocker]) -> list[str]:
    """State the lines one kind must produce, without the implementation."""
    references = [item.reference for item in group]
    ordered = sorted(references, key=int if kind in _PID_KINDS else str)
    shown = ordered[:_LISTED] if kind in _PATH_KINDS else ordered
    return [explain(_ROOT, [Blocker(kind, reference)])[0] for reference in shown]


@given(reasons=_REASONS, data=st.data())
def test_each_kind_lists_its_first_five_paths_and_counts_the_rest(
    reasons: list[Blocker], data: st.DataObject
) -> None:
    """Path kinds are capped, every process is listed, nothing is lost."""
    lines = explain(_ROOT, reasons)

    remaining = list(lines)
    for kind in dict.fromkeys(item.kind for item in reasons):
        group = [item for item in reasons if item.kind is kind]
        expected = _expected(kind, group)
        assert remaining[: len(expected)] == expected, (kind, lines)
        del remaining[: len(expected)]
        if hidden := len(group) - len(expected):
            assert remaining.pop(0).startswith(f"and {hidden} more "), (kind, lines)
        shuffled = data.draw(st.permutations(group))
        assert explain(_ROOT, shuffled) == explain(_ROOT, group), kind
    assert not remaining, "No line beyond the listed kinds"


@given(git_state=_REASONS, blockers=_REASONS)
def test_the_totals_count_every_entry(
    git_state: list[Blocker], blockers: list[Blocker]
) -> None:
    """The preview totals are the input lengths, not the lines shown."""
    preview = Preview(
        identifier=TaskId("cache/demo"),
        category=Category.CACHE,
        owner="tester",
        expires_at=None,
        reproducible=True,
        recoverable=False,
        reason=RetentionReason.EXPIRED,
        size=0,
        git_state=git_state,
        blockers=blockers,
        unclassified=[],
        token=None,
    )

    report = _preview_report(_ROOT, preview)

    assert report["git_state_total"] == len(git_state), report
    assert report["blockers_total"] == len(blockers), report
