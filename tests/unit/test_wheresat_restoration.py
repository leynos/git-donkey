"""Failure boundaries and generated histories for inherited content restoration."""

from __future__ import annotations

import dataclasses
import typing as typ

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from git_donkey import (
    stack_store,
    wheresat_collect,
    wheresat_facts,
    wheresat_gates,
    wheresat_graph,
)
from git_donkey.wheresat_errors import WheresatGraphError
from git_donkey.wheresat_records import BoundaryRequest, GateOutcome, range_key
from tests import git_repo_helpers
from tests.unit.test_wheresat_facts import (
    _CHILD,
    _CHILD_EDIT,
    _PARENT_FILE,
    _PARENT_WORK,
    _collected,
    _facts,
    _fault_text,
    _gate_seven,
    _squashed_parent,
)
from tests.unit.wheresat_helpers import DEFAULT_WINDOW

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from git_donkey import wheresat_ports
    from git_donkey.wheresat_records import PathChange


@pytest.mark.parametrize("missing", ["landing", "matching"])
def test_unreadable_restoration_changes_leave_the_range_unanswered(
    tmp_path: Path, missing: str
) -> None:
    """Neither a missing landing diff nor a missing matching diff proves safety."""
    shape = _squashed_parent(tmp_path)
    git_repo_helpers.commit_file(
        shape.repo, shape.root / _PARENT_FILE, _CHILD_EDIT, "Edit"
    )
    restored = git_repo_helpers.commit_file(
        shape.repo, shape.root / _PARENT_FILE, _PARENT_WORK, "Restore"
    )
    tip = git_repo_helpers.advance(shape.repo, message="Child work")

    class MissingChanges(wheresat_graph.GitWheresatGraph):
        """Fail one particular raw diff at the production graph boundary."""

        def changed_paths(self, base: str, tip: str) -> cabc.Mapping[str, PathChange]:
            """Answer every diff except the selected unavailable comparison."""
            refused = shape.landed if missing == "landing" else restored
            if tip == refused and base == f"{refused}^":
                message = "restoration diff unavailable"
                raise WheresatGraphError(message)
            return super().changed_paths(base, tip)

    shape = dataclasses.replace(shape, graph=MissingChanges(shape.repo))
    collected = _collected(shape, candidate=shape.boundary, child_tip=tip)
    assert range_key(shape.boundary, tip) not in collected.facts.landed_twins, collected
    assert any(
        "restoration diff unavailable" in _fault_text(one) for one in collected.faults
    ), collected
    assert _gate_seven(shape, tip, collected.facts).outcome is not GateOutcome.PASSED, (
        collected
    )
    if missing == "landing":
        assert any(
            "landing changes unavailable" in _fault_text(one)
            for one in collected.faults
        ), collected


def test_a_boundary_outside_child_history_cannot_clear_a_tree_match(
    tmp_path: Path,
) -> None:
    """An unrelated matching tree does not establish inherited content."""
    shape = _squashed_parent(tmp_path)
    shape.repo.git.checkout("-b", "unrelated", f"{shape.boundary}^")
    boundary = git_repo_helpers.commit_file(
        shape.repo, shape.root / _PARENT_FILE, _PARENT_WORK, "Same tree elsewhere"
    )
    shape.repo.git.checkout(_CHILD)
    git_repo_helpers.commit_file(
        shape.repo, shape.root / _PARENT_FILE, _CHILD_EDIT, "Edit"
    )
    restored = git_repo_helpers.commit_file(
        shape.repo, shape.root / _PARENT_FILE, _PARENT_WORK, "Restore"
    )
    tip = git_repo_helpers.advance(shape.repo, message="Child work")
    facts = _facts(shape, candidate=boundary, child_tip=tip)
    assert restored in facts.landed_twins[range_key(boundary, tip)], facts


@settings(max_examples=12, deadline=None)
@given(st.lists(st.sampled_from(["edit", "restore", "delete"]), min_size=1, max_size=5))
def test_generated_child_histories_keep_exact_reapplications(
    actions: list[str],
) -> None:
    """The tree clause agrees with independently observed first-parent diffs."""
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as directory:
        shape = _squashed_parent(Path(directory))
        expected = []
        exists = True
        content = _PARENT_WORK
        for index, action in enumerate(actions):
            path = shape.root / _PARENT_FILE
            previous = (exists, content)
            exists, content = _apply_action(path, action)
            shape.repo.git.add("-A")
            shape.repo.git.commit("--allow-empty", "-m", f"Child action {index}")
            if (not previous[0], exists, content) == (True, True, _PARENT_WORK):
                expected.append(shape.repo.head.commit.hexsha)
        tip = git_repo_helpers.advance(shape.repo, message="Final child commit")
        facts = _facts(shape, candidate=shape.boundary, child_tip=tip)
        assert facts.landed_twins[range_key(shape.boundary, tip)] == tuple(expected), (
            facts
        )
        tree = wheresat_gates._tree_clause(shape.boundary, tip, facts)
        assert (tree.outcome is GateOutcome.FAILED) == bool(expected), tree


def test_matching_commit_comparisons_are_shared_between_ranges(tmp_path: Path) -> None:
    """Nested replay ranges reuse the same first-parent comparison result."""
    shape = _squashed_parent(tmp_path)
    shape.repo.git.rm(_PARENT_FILE)
    shape.repo.git.commit("-m", "Delete inherited path")
    restored = git_repo_helpers.commit_file(
        shape.repo, shape.root / _PARENT_FILE, _PARENT_WORK, "Restore"
    )
    tip = git_repo_helpers.advance(shape.repo, message="Child work")
    calls: list[tuple[str, str]] = []

    class CountChanges(wheresat_graph.GitWheresatGraph):
        """Record raw diff operands while using Git for their answers."""

        def changed_paths(self, base: str, tip: str) -> cabc.Mapping[str, PathChange]:
            """Count the actual comparison, including the first-parent spelling."""
            calls.append((base, tip))
            return super().changed_paths(base, tip)

    shape = dataclasses.replace(shape, graph=CountChanges(shape.repo))
    context = wheresat_collect.CollectionContext(
        request=BoundaryRequest(
            branch=_CHILD,
            child_tip=tip,
            target=shape.target,
            parent=None,
            deep=False,
            heuristic_window=DEFAULT_WINDOW,
            offline=False,
        ),
        target_ref=None,
        parent=None,
        graph=typ.cast("wheresat_ports.WheresatGraph", shape.graph),
        records=stack_store.GitStackRecordReader(shape.repo),
    )
    landing = shape.repo.commit(shape.landed)
    changes = wheresat_graph.GitWheresatGraph(shape.repo).changed_paths(
        landing.parents[0].hexsha, shape.landed
    )
    repeat = wheresat_facts._landing_comparison(context, changes)
    for _ in range(2):
        matches, fault = wheresat_facts._reapplications((restored,), repeat)
        assert matches == (restored,), matches
        assert fault is None, fault
    assert calls == [(f"{restored}^", restored)], calls


def _apply_action(path: Path, action: str) -> tuple[bool, str]:
    """Apply one generated operation to the inherited path."""
    if action == "delete":
        path.unlink(missing_ok=True)
        return False, ""
    content = _CHILD_EDIT if action == "edit" else _PARENT_WORK
    path.write_text(content, encoding="utf-8")
    return True, content
