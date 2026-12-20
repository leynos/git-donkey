"""Target movement must leave incompatible fork-point evidence unanswered."""

from __future__ import annotations

import dataclasses
import tempfile
import typing as typ
from pathlib import Path

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from git_donkey import (
    stack_record_git,
    stack_records,
    stack_store,
    stack_writes,
    wheresat,
    wheresat_collect,
)
from git_donkey.stack_record_ports import RefName
from git_donkey.wheresat_graph import GitWheresatGraph
from git_donkey.wheresat_records import BoundaryRequest
from tests.integration.test_wheresat_deep_comparison import (
    TRUNK,
    DeepScenario,
    _run,
    _squashed_work,
)
from tests.integration.wheresat_helpers import (
    Status,
    WheresatRun,
    in_directory,
    require_stream_snapshot,
    run_wheresat,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from syrupy.assertion import SnapshotAssertion

pytestmark = pytest.mark.timeout(120)


def test_target_reset_cannot_supply_the_second_derived_source(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    snapshot: SnapshotAssertion,
) -> None:
    """The same merge base needs a fork point from the same target state."""
    named = dataclasses.replace(_squashed_work(tmp_path), onto=TRUNK)
    stable = _run(named, capsys, deep=False)
    assert stable.exit_code == Status.ESTABLISHED, stable.envelope
    assert stable.envelope["oldBase"] == named.base, stable.envelope

    class ResetGraph(GitWheresatGraph):
        """Reset the named target immediately after reading the pinned merge base."""

        def merge_bases(self, left: str, right: str) -> tuple[str, ...]:
            """Keep the original answer while moving the live branch."""
            bases = super().merge_bases(left, right)
            self.repo.git.update_ref("refs/heads/main", named.base)
            return bases

    moved = _run(named, capsys, deep=False, graph=ResetGraph(named.repo))
    assert named.repo.commit(TRUNK).hexsha == named.base, "the reset must run"
    assert moved.exit_code == Status.INDETERMINATE, moved.envelope
    require_stream_snapshot(moved, snapshot)


@pytest.mark.parametrize("restore", [False, True], ids=["move", "move-and-return"])
def test_target_motion_during_fork_point_is_unanswered(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    snapshot: SnapshotAssertion,
    *,
    restore: bool,
) -> None:
    """Reflog evidence read during a target movement cannot corroborate a boundary."""
    scenario = dataclasses.replace(_squashed_work(tmp_path), onto=TRUNK)
    stable = _run(scenario, capsys, deep=False)
    assert stable.exit_code == Status.ESTABLISHED, stable.envelope
    assert stable.envelope["oldBase"] == scenario.base, stable.envelope
    query = scenario.repo.git.merge_base
    observations: list[str] = []

    def moving_query(_git: object, *args: str, **kwargs: object) -> object:
        """Move the target while Git is answering its fork-point question."""
        if "--fork-point" not in args:
            return query(*args, **kwargs)
        scenario.repo.git.update_ref("refs/heads/main", scenario.base)
        answer = query(*args, **kwargs)
        observations.append(scenario.repo.commit(TRUNK).hexsha)
        if restore:
            scenario.repo.git.update_ref("refs/heads/main", scenario.trunk_tip)
        return answer

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            type(scenario.repo.git), "merge_base", moving_query, raising=False
        )
        moved = _run(scenario, capsys, deep=False)
    assert observations, "the interleaving must execute the fork-point query"
    assert moved.exit_code == Status.INDETERMINATE, moved.envelope
    require_stream_snapshot(moved, snapshot)


def test_generated_target_motions_preserve_consistency(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Generated moves, restores and queries never corroborate transient targets."""

    @given(
        motions=st.lists(st.lists(st.booleans(), max_size=4), min_size=1, max_size=5)
    )
    @example(motions=[[], [False, True], [True]])
    def check(motions: list[list[bool]]) -> None:
        """Compare each query's verdict with whether its target ever moved."""
        with tempfile.TemporaryDirectory() as root:
            scenario = dataclasses.replace(_squashed_work(Path(root)), onto=TRUNK)
            for moves in motions:
                scenario.repo.git.update_ref("refs/heads/main", scenario.trunk_tip)
                with monkeypatch.context() as patch:
                    patch.setattr(
                        type(scenario.repo.git),
                        "merge_base",
                        _query_with_moves(scenario, moves),
                        raising=False,
                    )
                    run = _run(scenario, capsys, deep=False)
                expected = (
                    Status.INDETERMINATE
                    if any(not restore for restore in moves)
                    else Status.ESTABLISHED
                )
                assert run.exit_code == expected, run.envelope
                if expected == Status.INDETERMINATE:
                    assert "fork-point collection" in str(run.envelope["reasons"]), (
                        run.envelope
                    )
                if expected == Status.ESTABLISHED:
                    assert run.envelope["oldBase"] == scenario.base, run.envelope

    check()


def test_target_without_reflog_cannot_corroborate_transient_target(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A round trip without reflog entries cannot supply independent evidence."""
    scenario = dataclasses.replace(_squashed_work(tmp_path), onto=TRUNK)
    scenario.repo.git.config("core.logAllRefUpdates", "false")
    (Path(scenario.repo.git_dir) / "logs/refs/heads/main").unlink()
    query = scenario.repo.git.merge_base
    observations: list[object] = []

    def moving_query(_git: object, *args: str, **kwargs: object) -> object:
        """Obtain the transient fork point before restoring the unlogged target."""
        if "--fork-point" not in args:
            return query(*args, **kwargs)
        scenario.repo.git.update_ref("refs/heads/main", scenario.base)
        answer = query(*args, **kwargs)
        observations.append(answer)
        scenario.repo.git.update_ref("refs/heads/main", scenario.trunk_tip)
        return answer

    monkeypatch.setattr(
        type(scenario.repo.git), "merge_base", moving_query, raising=False
    )
    moved = _run(scenario, capsys, deep=False)
    assert observations, "the transient fork-point query must run"
    assert observations[0] == (0, scenario.base, ""), (
        "Git must answer with the transient merge base"
    )
    assert not scenario.repo.git.reflog("show", "refs/heads/main"), "no reflog expected"
    assert moved.exit_code == Status.REFUSED, moved.envelope
    assert moved.envelope["oldBase"] is None, moved.envelope
    assert "fork-point" not in str(moved.envelope["candidates"]), moved.envelope


def _query_with_moves(
    scenario: DeepScenario, moves: list[bool]
) -> cabc.Callable[..., object]:
    """Wrap the real query with generated transitions inside the fork-point read."""
    query = scenario.repo.git.merge_base

    def moving_query(_git: object, *args: str, **kwargs: object) -> object:
        """Apply each transition before reading the transient fork point."""
        if "--fork-point" in args:
            for restore in moves:
                target = scenario.trunk_tip if restore else scenario.base
                scenario.repo.git.update_ref("refs/heads/main", target)
        return query(*args, **kwargs)

    return moving_query


def test_absent_reflog_keeps_independent_attestation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An absent derived source does not veto an attested boundary."""
    scenario = dataclasses.replace(_squashed_work(tmp_path), onto=TRUNK)
    scenario.repo.git.config("core.logAllRefUpdates", "false")
    (Path(scenario.repo.git_dir) / "logs/refs/heads/main").unlink()
    record = stack_records.StackRecord(
        branch="child",
        parent=stack_records.StackParent(branch=TRUNK, pull_request=None),
        base=scenario.base,
        recorded_from=scenario.child_tip,
        evidence=stack_records.EVIDENCE_BIRTH,
    )
    stack_writes.GitStackRecordWriter(scenario.repo).create(record)
    run = _run(scenario, capsys, deep=False)
    assert run.exit_code == Status.ESTABLISHED, run.envelope
    assert run.envelope["oldBase"] == scenario.base, run.envelope


def test_tombstone_fork_point_keeps_its_identity_while_target_moves(
    tmp_path: Path,
) -> None:
    """The real tombstone query stays usable when a separate named target moves."""
    scenario = _squashed_work(tmp_path)
    tombstone = RefName(stack_record_git.tombstone_ref_path("parent"))
    scenario.repo.git.update_ref("--create-reflog", tombstone, scenario.base)

    class MovingTarget(GitWheresatGraph):
        """Move the target only when the tombstone fork point is being read."""

        def fork_point(self, upstream_ref: RefName, head: str) -> str | None:
            """Keep the tombstone stable while changing the separate target."""
            self.repo.git.update_ref("refs/heads/main", scenario.base)
            return super().fork_point(upstream_ref, head)

    context = wheresat_collect.CollectionContext(
        request=BoundaryRequest(
            branch="child",
            child_tip=scenario.child_tip,
            target=scenario.trunk_tip,
            parent=None,
            deep=False,
            heuristic_window=1,
            offline=True,
        ),
        target_ref=RefName("refs/heads/main"),
        parent=None,
        graph=MovingTarget(scenario.repo),
        records=stack_store.GitStackRecordReader(scenario.repo),
    )
    answer = wheresat_collect._fork_point(context, tombstone)
    assert scenario.repo.commit(TRUNK).hexsha == scenario.base, "the target must move"
    assert answer == scenario.base, (
        "the tombstone must retain its own fork-point answer"
    )


@pytest.mark.parametrize("window", ["after-merge-base", "after-target-check"])
def test_reflog_changes_outside_query_bracket_are_unanswered(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], window: str
) -> None:
    """One observation must span target resolution and the whole fork-point read."""
    scenario = dataclasses.replace(_squashed_work(tmp_path), onto=TRUNK)
    stable = _run(scenario, capsys, deep=False)
    assert stable.exit_code == Status.ESTABLISHED, stable.envelope
    transient: list[str] = []

    def move_target() -> None:
        """Record that Git can return the pinned merge base at the transient target."""
        scenario.repo.git.update_ref("refs/heads/main", scenario.base)
        transient.append(
            scenario.repo.git.merge_base(
                "--fork-point", "refs/heads/main", scenario.child_tip
            )
        )

    class WindowGraph(GitWheresatGraph):
        """Move the ref in one of the gaps outside the query's local snapshots."""

        def merge_bases(self, left: str, right: str) -> tuple[str, ...]:
            """Complete a ref round trip before the collector checks the target."""
            answer = super().merge_bases(left, right)
            if window == "after-merge-base":
                move_target()
                self.repo.git.update_ref("refs/heads/main", scenario.trunk_tip)
            return answer

        def resolve(self, rev: str | RefName) -> str:
            """Move the ref after the collector reads its pinned identity."""
            answer = super().resolve(rev)
            if window == "after-target-check" and rev == "refs/heads/main":
                move_target()
            return answer

        def fork_point(self, upstream_ref: RefName, head: str) -> str | None:
            """Restore the target after both query-local reflog snapshots."""
            answer = super().fork_point(upstream_ref, head)
            self.repo.git.update_ref("refs/heads/main", scenario.trunk_tip)
            return answer

    moved = _run(scenario, capsys, deep=False, graph=WindowGraph(scenario.repo))
    assert transient, "the ref movement must run"
    assert set(transient) == {scenario.base}, "Git must return the pinned merge base"
    assert moved.exit_code == Status.INDETERMINATE, moved.envelope


def test_default_branch_observation_covers_a_transient_fork_point(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An omitted onto option must retain the default remote ref's observation."""
    scenario = _squashed_work(tmp_path)
    scenario.repo.create_remote("origin", str(tmp_path / "unused.git"))
    default_ref = RefName("refs/remotes/origin/main")
    scenario.repo.git.update_ref("--create-reflog", default_ref, scenario.base)
    scenario.repo.git.update_ref(default_ref, scenario.trunk_tip)
    scenario.repo.git.symbolic_ref("refs/remotes/origin/HEAD", default_ref)
    options = wheresat.WheresatOptions(branch="child", offline=True, json=True)
    transient: list[str] = []

    def run(graph: GitWheresatGraph | None = None) -> WheresatRun:
        """Run the command without a named replay target."""
        with in_directory(scenario.root):
            return run_wheresat(options, capsys, graph=graph)

    stable = run()
    assert stable.exit_code == Status.ESTABLISHED, stable.envelope
    assert stable.envelope["target"] == scenario.trunk_tip, (
        "the principal remote's default ref must provide the target"
    )
    assert stable.envelope["oldBase"] == scenario.base, stable.envelope

    class MovingDefault(GitWheresatGraph):
        """Move the default ref inside its graph-port query and restore it afterward."""

        def fork_point(self, upstream_ref: RefName, head: str) -> str | None:
            """Read a transient ref between the collector's target identity checks."""
            assert upstream_ref == default_ref, (
                "the query must use the remote default ref"
            )
            self.repo.git.update_ref(default_ref, scenario.base)
            answer = super().fork_point(upstream_ref, head)
            if answer is not None:
                transient.append(answer)
            self.repo.git.update_ref(default_ref, scenario.trunk_tip)
            return answer

    moved = run(MovingDefault(scenario.repo))
    assert transient == [scenario.base], (
        "the transient Git answer must be the merge base"
    )
    assert moved.exit_code == Status.INDETERMINATE, moved.envelope
    assert "changed since target resolution" in str(moved.envelope["reasons"]), (
        "the common default-ref observation must detect the movement"
    )
