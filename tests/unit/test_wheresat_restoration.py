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
    wheresat_records,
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
    _SquashedParent,
)
from tests.unit.wheresat_helpers import DEFAULT_WINDOW

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from git_donkey import wheresat_ports
    from git_donkey.wheresat_records import PathChange


@pytest.mark.parametrize(
    ("missing", "unrelated"),
    [("landing", False), ("matching", False), ("landing", True)],
)
def test_unreadable_restoration_changes_leave_the_range_unanswered(
    tmp_path: Path, missing: str, *, unrelated: bool
) -> None:
    """Neither a missing landing diff nor a missing matching diff proves safety."""
    shape = _squashed_parent(tmp_path)
    if unrelated:
        git_repo_helpers.commit_file(
            shape.repo, shape.root / "extra.txt", "child", "Unrelated child work"
        )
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
    faults = " ".join(map(_fault_text, collected.faults))
    assert "restoration diff unavailable" in faults, collected
    assert _gate_seven(shape, tip, collected.facts).outcome is not GateOutcome.PASSED, (
        collected
    )
    if unrelated:
        assert range_key(shape.boundary, tip) in collected.facts.prefix_changes, (
            collected
        )
    if missing == "landing":
        assert "landing changes unavailable" in faults, collected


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
@given(
    st.lists(
        st.sampled_from(["edit", "other", "restore", "delete"]), min_size=1, max_size=5
    )
)
def test_generated_child_histories_keep_reapplications(
    actions: list[str],
) -> None:
    """A reset followed by landed content remains unsafe across generated histories."""
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as directory:
        shape = _squashed_parent(Path(directory))
        expected = []
        deviations: set[str | None] = set()
        exists = True
        content = _PARENT_WORK
        for index, action in enumerate(actions):
            previous = (exists, content)
            exists, content = _apply_action(shape.root / _PARENT_FILE, action)
            shape.repo.git.add("-A")
            shape.repo.git.commit("--allow-empty", "-m", f"Child action {index}")
            if _model_restoration(deviations, previous, (exists, content)):
                expected.append(shape.repo.head.commit.hexsha)
        tip = git_repo_helpers.commit_file(
            shape.repo, shape.root / "extra.txt", "child", "Final child commit"
        )
        facts = _facts(shape, candidate=shape.boundary, child_tip=tip)
        assert bool(facts.landed_twins[range_key(shape.boundary, tip)]) == bool(
            expected
        ), facts
        tree = wheresat_gates._tree_clause(shape.boundary, tip, facts)
        assert (tree.outcome is GateOutcome.FAILED) == bool(expected), tree
        tree = _gate_seven(shape, tip, facts)
        assert tree.outcome is (
            GateOutcome.FAILED if expected else GateOutcome.PASSED
        ), tree


def test_repeated_matching_commit_comparisons_agree(tmp_path: Path) -> None:
    """Repeated comparisons retain the same exact reapplication outcome."""
    shape = _squashed_parent(tmp_path)
    shape.repo.git.rm(_PARENT_FILE)
    shape.repo.git.commit("-m", "Delete inherited path")
    restored = git_repo_helpers.commit_file(
        shape.repo, shape.root / _PARENT_FILE, _PARENT_WORK, "Restore"
    )
    tip = git_repo_helpers.advance(shape.repo, message="Child work")
    shape = dataclasses.replace(
        shape, graph=wheresat_graph.GitWheresatGraph(shape.repo)
    )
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
    repeat = wheresat_facts._landing_comparison(context.graph, changes)
    for _ in range(2):
        matches, fault = wheresat_facts._reapplications((restored,), repeat)
        assert matches == (restored,), matches
        assert fault is None, fault


def _apply_action(path: Path, action: str) -> tuple[bool, str]:
    """Apply one generated operation to the inherited path."""
    if action == "delete":
        path.unlink(missing_ok=True)
        return False, ""
    content = {"edit": _CHILD_EDIT, "other": "partial"}.get(action, _PARENT_WORK)
    path.write_text(content, encoding="utf-8")
    return True, content


@pytest.mark.parametrize("inherits_landing", [False, True])
def test_tree_matches_require_proven_inherited_content(
    tmp_path: Path, *, inherits_landing: bool
) -> None:
    """A different boundary tree keeps a non-identical landed-tree change unsafe."""
    shape = _squashed_parent(tmp_path)
    if inherits_landing:
        shape.repo.git.rm(_PARENT_FILE)
        shape.repo.git.commit("-m", "Delete inherited path")
    else:
        boundary = git_repo_helpers.commit_file(
            shape.repo, shape.root / _PARENT_FILE, _CHILD_EDIT, "Earlier child content"
        )
        shape = dataclasses.replace(shape, boundary=boundary)
    restored = git_repo_helpers.commit_file(
        shape.repo, shape.root / _PARENT_FILE, _PARENT_WORK, "Reach landed content"
    )
    tip = git_repo_helpers.advance(shape.repo, message="Later child work")
    facts = _facts(shape, candidate=shape.boundary, child_tip=tip)

    assert restored in facts.landed_twins[range_key(shape.boundary, tip)], facts
    assert _gate_seven(shape, tip, facts).outcome is not GateOutcome.PASSED, facts


@pytest.mark.parametrize("window", [1, DEFAULT_WINDOW])
def test_a_split_reapplication_cannot_clear_the_tree_clause(
    tmp_path: Path, window: int
) -> None:
    """Recreating the landed file across two commits still repeats the landing."""
    shape = _squashed_parent(tmp_path)
    shape.repo.git.rm(_PARENT_FILE)
    shape.repo.git.commit("-m", "Delete inherited path")
    git_repo_helpers.commit_file(
        shape.repo, shape.root / _PARENT_FILE, "partial", "Partial addition"
    )
    completed = git_repo_helpers.commit_file(
        shape.repo, shape.root / _PARENT_FILE, _PARENT_WORK, "Complete addition"
    )
    tip = git_repo_helpers.commit_file(
        shape.repo, shape.root / "extra.txt", "child", "Child work"
    )
    collected = _collected(
        shape, candidate=shape.boundary, child_tip=tip, window=window
    )
    facts = collected.facts
    if window == 1:
        assert range_key(shape.boundary, tip) not in facts.landed_twins, facts
        assert any(
            "restoration prefix changes unavailable" in _fault_text(one)
            for one in collected.faults
        ), collected
    else:
        assert completed in facts.landed_twins[range_key(shape.boundary, tip)], facts
    assert _gate_seven(shape, tip, facts).outcome is not GateOutcome.PASSED, facts


def test_cache_shares_first_parent_diffs_across_nested_ranges(tmp_path: Path) -> None:
    """Two replay ranges inspect their shared matching commit only once."""
    shape = _squashed_parent(tmp_path)
    second = git_repo_helpers.advance(shape.repo, message="Second boundary")
    shape.repo.git.rm(_PARENT_FILE)
    shape.repo.git.commit("-m", "Delete inherited path")
    restored = git_repo_helpers.commit_file(
        shape.repo, shape.root / _PARENT_FILE, _PARENT_WORK, "Restore"
    )
    tip = git_repo_helpers.commit_file(
        shape.repo, shape.root / "extra.txt", "child", "Child work"
    )
    calls: list[tuple[str, str]] = []

    class CountFirstParent(wheresat_graph.GitWheresatGraph):
        """Observe diff reads while Git supplies every answer."""

        def changed_paths(self, base: str, tip: str) -> cabc.Mapping[str, PathChange]:
            """Record the operands of each actual diff read."""
            calls.append((base, tip))
            return super().changed_paths(base, tip)

    _compare_nested_ranges(
        shape, (shape.boundary, second), tip, CountFirstParent(shape.repo)
    )
    assert calls.count((f"{restored}^", restored)) == 1, calls


def _compare_nested_ranges(
    shape: _SquashedParent,
    boundaries: tuple[str, str],
    tip: str,
    graph: wheresat_ports.WheresatGraph,
) -> None:
    """Exercise the shared comparison cache through two real replay ranges."""
    landing = graph.changed_paths(f"{shape.landed}^", shape.landed)
    comparison = wheresat_facts._TreeComparison(
        graph,
        tip,
        graph.tree_of(shape.landed),
        {},
        wheresat_facts._landing_comparison(graph, landing),
    )
    replay = wheresat_facts._ReplayEvidence(
        {
            range_key(boundary, tip): wheresat_records.CommitRange(
                graph.commits_in_range(boundary, tip)
            )
            for boundary in boundaries
        },
        landing,
        wheresat_facts._AncestryAnswers({
            (boundary, tip): wheresat_records.Ancestry.ANCESTOR
            for boundary in boundaries
        }),
        {},
    )
    for boundary in boundaries:
        matches, fault = comparison.for_range(boundary, replay)
        assert matches, "each range must retain its shared exact reapplication"
        assert fault is None, fault


@pytest.mark.parametrize("separate_restorations", [False, True])
def test_multiple_intermediate_states_cannot_prove_simple_restoration(
    tmp_path: Path, *, separate_restorations: bool
) -> None:
    """Overwriting and rebuilding content can split reapplication without a delete."""
    shape = _squashed_parent(tmp_path)
    contents = (
        ["overwritten", _PARENT_WORK, "partial", _PARENT_WORK]
        if separate_restorations
        else ["overwritten", "partial", _PARENT_WORK]
    )
    for content in contents:
        completed = git_repo_helpers.commit_file(
            shape.repo, shape.root / _PARENT_FILE, content, "Child edit"
        )
    tip = git_repo_helpers.commit_file(
        shape.repo, shape.root / "extra.txt", "child", "Child work"
    )
    facts = _facts(shape, candidate=shape.boundary, child_tip=tip)
    wanted = GateOutcome.PASSED if separate_restorations else GateOutcome.FAILED
    assert _gate_seven(shape, tip, facts).outcome is wanted, facts
    assert (
        completed in facts.landed_twins[range_key(shape.boundary, tip)]
    ) is not separate_restorations, facts


def _ambiguous_deviations(states: set[str | None]) -> bool:
    """Model histories whose content visits absence or multiple other texts."""
    return len(states) > 1 or None in states


def _model_restoration(
    deviations: set[str | None], previous: tuple[bool, str], current: tuple[bool, str]
) -> bool:
    """Classify one generated transition and close each restoration interval."""
    content = current[1] if current[0] else None
    if content != _PARENT_WORK:
        deviations.add(content)
        return False
    ambiguous = previous != current and _ambiguous_deviations(deviations)
    deviations.clear()
    return ambiguous


@pytest.mark.parametrize("interwoven", [False, True])
@pytest.mark.parametrize("simple", [False, True])
def test_path_restoration_ignores_unrelated_child_work(
    tmp_path: Path, *, interwoven: bool, simple: bool
) -> None:
    """Independent child paths cannot hide ambiguous reconstruction of landed work."""
    shape = _squashed_parent(tmp_path)
    git_repo_helpers.commit_file(
        shape.repo, shape.root / "extra.txt", "child", "Child work first"
    )
    contents = (
        [_CHILD_EDIT, _PARENT_WORK]
        if simple
        else [_CHILD_EDIT, "partial", _PARENT_WORK]
    )
    for index, content in enumerate(contents):
        git_repo_helpers.commit_file(
            shape.repo, shape.root / _PARENT_FILE, content, "Parent path edit"
        )
        if interwoven:
            git_repo_helpers.commit_file(
                shape.repo, shape.root / "extra.txt", str(index), "Independent work"
            )
    tip = shape.repo.head.commit.hexsha
    facts = _facts(shape, candidate=shape.boundary, child_tip=tip)
    wanted = GateOutcome.PASSED if simple else GateOutcome.FAILED
    assert _gate_seven(shape, tip, facts).outcome is wanted, facts


@pytest.mark.parametrize("unreadable", [False, True])
def test_tree_comparison_uses_only_read_queries(
    tmp_path: Path, *, unreadable: bool
) -> None:
    """The comparison needs graph reads and leaves every repository artefact alone."""
    from tests.integration.wheresat_fingerprint import fingerprint

    shape = _squashed_parent(tmp_path)
    tip = git_repo_helpers.commit_file(
        shape.repo, shape.root / "extra.txt", "child", "Child work"
    )
    graph = wheresat_graph.GitWheresatGraph(shape.repo)
    before = fingerprint(shape.root, repo=shape.repo)

    class Reads:
        """Expose only the two queries the content comparison may issue."""

        @staticmethod
        def tree_of(rev: str) -> str:
            """Delegate the immutable tree lookup."""
            if unreadable:
                message = "tree query unavailable"
                raise WheresatGraphError(message)
            return graph.tree_of(rev)

        @staticmethod
        def changed_paths(base: str, tip: str) -> cabc.Mapping[str, PathChange]:
            """Delegate the immutable path comparison."""
            return graph.changed_paths(base, tip)

    read_graph = typ.cast("wheresat_ports.WheresatGraph", Reads())
    comparison = wheresat_facts._TreeComparison(
        graph=read_graph,
        child_tip=tip,
        tree=graph.tree_of(shape.landed),
        trees={},
        repeats=wheresat_facts._landing_comparison(
            read_graph, graph.changed_paths(f"{shape.landed}^", shape.landed)
        ),
    )
    matches, fault = comparison.matching_changes((tip,))
    assert not matches, matches
    if unreadable:
        assert fault is not None, "an unavailable tree must remain unanswered"
        assert "tree query unavailable" in fault.reason, fault
    else:
        assert fault is None, fault
    assert not before.differences(fingerprint(shape.root, repo=shape.repo)), before
