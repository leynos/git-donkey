"""Target movement must leave incompatible fork-point evidence unanswered."""

from __future__ import annotations

import dataclasses
import typing as typ

import pytest

from git_donkey.wheresat_graph import GitWheresatGraph
from tests.integration.test_wheresat_deep_comparison import TRUNK, _run, _squashed_work
from tests.integration.wheresat_helpers import Status

if typ.TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.timeout(120)


def test_target_reset_cannot_supply_the_second_derived_source(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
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


@pytest.mark.parametrize("restore", [False, True], ids=["move", "move-and-return"])
def test_target_motion_during_fork_point_is_unanswered(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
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
        scenario.repo.git.update_ref("refs/heads/main", scenario.base)
        answer = query(*args, **kwargs)
        observations.append(scenario.repo.commit(TRUNK).hexsha)
        if restore:
            scenario.repo.git.update_ref("refs/heads/main", scenario.trunk_tip)
        return answer

    monkeypatch.setattr(
        type(scenario.repo.git), "merge_base", moving_query, raising=False
    )
    moved = _run(scenario, capsys, deep=False)
    assert observations, "the interleaving must execute the fork-point query"
    assert moved.exit_code == Status.INDETERMINATE, moved.envelope
