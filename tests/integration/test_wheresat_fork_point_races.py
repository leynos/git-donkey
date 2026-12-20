"""Target movement must leave incompatible fork-point evidence unanswered."""

from __future__ import annotations

import dataclasses
import tempfile
import typing as typ
from pathlib import Path

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from git_donkey import stack_records, stack_writes
from git_donkey.wheresat_graph import GitWheresatGraph
from tests.integration.test_wheresat_deep_comparison import (
    TRUNK,
    DeepScenario,
    _run,
    _squashed_work,
)
from tests.integration.wheresat_helpers import Status, require_stream_snapshot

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
                    Status.INDETERMINATE if False in moves else Status.ESTABLISHED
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
