"""Recovery when a deleted parent's branch name is reused.

A child stacked on the first ``topic`` keeps the tip that incarnation held in
its record boundary. ``git plonk`` leaves that tip in a tombstone when it
deletes ``topic``. Recreating ``topic`` from the trunk does not go through the
record writer, so the old tombstone remains beside the new live branch and its
remote-tracking ref.

Recovery must select the incarnation the child actually inherited: the old
child's boundary descends through the old tombstone, while the new child's
boundary descends through the live branch. A second deletion must archive the
old tombstone as a generation rather than overwrite the evidence the old child
still needs. This suite builds both children in one repository and checks the
recovered heads and the command's verdict for each.
"""

from __future__ import annotations

import typing as typ

import pytest
from git import Repo

from git_donkey import (
    stack_record_git,
    stack_records,
    stack_store,
    stack_writes,
    wheresat,
    wheresat_heads,
)
from git_donkey.stack_record_ports import RefName
from git_donkey.wheresat_graph import GitWheresatGraph
from tests import git_repo_helpers
from tests.integration.conftest import _setup_repo
from tests.integration.plonk_helpers import (
    branch_ahead_of_trunk,
    create_stacked_git_donkey_worktree,
)
from tests.integration.wheresat_helpers import (
    Status,
    WheresatScenario,
    in_directory,
    report_tokens,
    run_wheresat,
    run_wheresat_in,
    worktree_root,
)

if typ.TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.timeout(120)

_TOPIC: typ.Final = "topic"
_OLD_CHILD: typ.Final = "old-child"
_NEW_CHILD: typ.Final = "new-child"
_GENERATION: typ.Final = "refs/stack-tombstone-generations"


class _Reused(typ.NamedTuple):
    """The commits and checkouts of the reused-parent scenario."""

    local_path: Path
    remote_path: Path
    old_boundary: str
    old_tip: str
    new_base: str
    new_tip: str
    advanced: str


def _commit_in_worktree(root: Path, branch: str, filename: str, text: str) -> str:
    """Commit ``text`` to ``filename`` in ``branch``'s worktree and return its tip."""
    worktree = worktree_root(root) / branch
    with Repo(worktree) as repo:
        (worktree / filename).write_text(text, encoding="utf-8")
        repo.git.add(filename)
        repo.git.commit("--no-gpg-sign", "--no-verify", "-m", f"work on {branch}")
        return repo.head.commit.hexsha


def _commit_on_topic(local_path: Path) -> str:
    """Create the recreated ``topic`` from the trunk with a distinct commit."""
    with Repo(local_path) as repo:
        repo.git.checkout("main")
        repo.git.branch(_TOPIC, "main")
        repo.git.checkout(_TOPIC)
        tip = git_repo_helpers.commit_file(
            repo,
            local_path / "recreated-topic.txt",
            "recreated topic work\n",
            "Recreate topic from trunk",
        )
        repo.git.checkout("main")
    return tip


def _entomb_topic(repo: Repo, tip: str) -> None:
    """Write ``tip`` as the tombstone, as ``git plonk`` does before deletion."""
    stack_writes.GitStackRecordWriter(repo).preserve_tip(_TOPIC, tip)
    repo.git.branch("-D", _TOPIC)


@pytest.fixture
def reused(tmp_path: Path) -> _Reused:
    """Build old and new children sharing the reused parent name ``topic``."""
    local_path, remote_path = _setup_repo(tmp_path)
    with in_directory(local_path):
        old_boundary = branch_ahead_of_trunk(local_path, _TOPIC)
        create_stacked_git_donkey_worktree(local_path, _OLD_CHILD, _TOPIC)
        old_child_tip = _commit_in_worktree(
            local_path, _OLD_CHILD, "old-child.txt", "work on old child\n"
        )
        with Repo(local_path) as repo:
            _entomb_topic(repo, old_boundary)
        new_base = _commit_on_topic(local_path)
        create_stacked_git_donkey_worktree(local_path, _NEW_CHILD, _TOPIC)
        new_child_tip = _commit_in_worktree(
            local_path, _NEW_CHILD, "new-child.txt", "work on new child\n"
        )
        with Repo(local_path) as repo:
            new_tip = git_repo_helpers.commit_on(repo, _TOPIC)
            repo.git.push("origin", _TOPIC)
            repo.git.fetch("origin")
    return _Reused(
        local_path=local_path,
        remote_path=remote_path,
        old_boundary=old_boundary,
        old_tip=old_child_tip,
        new_base=new_base,
        new_tip=new_child_tip,
        advanced=new_tip,
    )


def _recovered(
    local_path: Path, branch: str
) -> tuple[wheresat_heads.ParentHead | None, str | None]:
    """Return the parent head recovered for ``branch`` in ``local_path``."""
    with Repo(local_path) as repo:
        reader = stack_store.GitStackRecordReader(repo)
        return wheresat_heads.parent_head(
            GitWheresatGraph(repo), reader, reader.read(branch)
        )


def _scenario(
    reused: _Reused,
    *,
    child: str,
    boundary: str,
    tip: str,
) -> WheresatScenario:
    """Return a scenario that runs the command from ``child``'s worktree."""
    return WheresatScenario(
        local_path=reused.local_path,
        remote_path=reused.remote_path,
        boundary=boundary,
        tip=tip,
        child=child,
        parent=_TOPIC,
    )


def _assert_established(
    scenario: WheresatScenario, capsys: pytest.CaptureFixture[str]
) -> None:
    """Assert the run establishes a boundary with parent history intact."""
    run = run_wheresat_in(scenario, wheresat.WheresatOptions(explain=True), capsys)
    lines = report_tokens(run.stdout)
    assert run.exit_code == Status.ESTABLISHED, run.stderr
    assert ("passed", "parent-history-intact") in lines, (
        f"the recovered parent head must keep the boundary intact, got:\n{run.stdout}"
    )


def test_each_child_recovers_its_own_parent_incarnation(
    reused: _Reused,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The old child gets the old tombstone; the new child gets the live topic."""
    old_head, old_reason = _recovered(reused.local_path, _OLD_CHILD)
    new_head, new_reason = _recovered(reused.local_path, _NEW_CHILD)

    assert old_reason is None, "the old child recovers without a fault"
    assert new_reason is None, "the new child recovers without a fault"
    assert old_head == wheresat_heads.ParentHead(
        reused.old_boundary, RefName(stack_record_git.tombstone_ref_path(_TOPIC))
    ), "the old child's boundary selects the old incarnation's tombstone"
    assert new_head == wheresat_heads.ParentHead(
        reused.advanced, RefName(f"refs/heads/{_TOPIC}")
    ), "the new child's boundary selects the current live parent"

    _assert_established(
        _scenario(
            reused,
            child=_OLD_CHILD,
            boundary=reused.old_boundary,
            tip=reused.old_tip,
        ),
        capsys,
    )
    _assert_established(
        _scenario(
            reused,
            child=_NEW_CHILD,
            boundary=reused.new_base,
            tip=reused.new_tip,
        ),
        capsys,
    )


def test_a_second_deletion_retains_the_old_incarnation_as_a_generation(
    reused: _Reused,
) -> None:
    """Overwriting the primary tombstone keeps the old tip for the old child.

    The recreated topic is evolved and deleted a second time. The old primary
    tombstone's tip is not an ancestor of the new tip, so the deletion archives
    it under the generation-qualified namespace before writing the new primary.
    The old child still recovers the archived incarnation, while the new child
    recovers the live remote-tracking ref.
    """
    with Repo(reused.local_path) as repo:
        _entomb_topic(repo, reused.advanced)

    old_head, old_reason = _recovered(reused.local_path, _OLD_CHILD)
    new_head, new_reason = _recovered(reused.local_path, _NEW_CHILD)

    generation = stack_record_git.tombstone_generation_ref_path(
        _TOPIC, reused.old_boundary
    )
    assert generation.startswith(f"{_GENERATION}/"), (
        "the earlier tombstone is retained in the generation namespace"
    )
    assert old_reason is None, "the old child still recovers without a fault"
    assert new_reason is None, "the new child still recovers without a fault"
    assert old_head == wheresat_heads.ParentHead(
        reused.old_boundary, RefName(generation)
    ), "the old child is answered by the archived generation"
    assert new_head == wheresat_heads.ParentHead(
        reused.advanced, RefName(f"refs/remotes/origin/{_TOPIC}")
    ), "the new child is answered by the remote-tracking ref"


def test_divergent_incarnations_sharing_the_child_boundary_are_indeterminate(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Two compatible parent tips that diverged leave the incarnation undecided.

    Both the old tombstone and the recreated live branch descend from the
    child's recorded boundary, so ancestry alone cannot say which incarnation
    the child inherited. Reporting either one would let the gates reason from a
    parent head the evidence does not identify; the ladder reports the
    ambiguity as a fault and the run is indeterminate.
    """
    root = tmp_path / "divergent"
    repo = git_repo_helpers.seed_repo(root)
    base = repo.head.commit.hexsha
    repo.git.checkout("-b", _TOPIC)
    old_tip = git_repo_helpers.commit_file(
        repo, root / "old-topic.txt", "old topic\n", "Old topic"
    )
    writer = stack_writes.GitStackRecordWriter(repo)
    writer.preserve_tip(_TOPIC, old_tip)
    repo.git.checkout("main")
    repo.git.branch("-D", _TOPIC)
    repo.git.checkout("-b", _TOPIC, base)
    git_repo_helpers.commit_file(
        repo, root / "new-topic.txt", "new topic\n", "New topic"
    )
    repo.git.checkout("-b", _OLD_CHILD, base)
    child_tip = git_repo_helpers.commit_file(
        repo, root / "child.txt", "child work\n", "Child work"
    )
    writer.create(
        stack_records.StackRecord(
            branch=_OLD_CHILD,
            parent=stack_records.StackParent(branch=_TOPIC, pull_request=None),
            base=base,
            recorded_from=child_tip,
            evidence=stack_records.EVIDENCE_BIRTH,
        )
    )

    head, reason = _recovered(root, _OLD_CHILD)

    assert head is None, "the divergent incarnation must not be guessed"
    assert reason is not None, "the undecidable parent head carries a fault"
    assert "ambiguous" in reason, f"the fault must name the ambiguity, got {reason!r}"
    assert "divergent" in reason, f"the fault must name the divergence, got {reason!r}"

    options = wheresat.WheresatOptions(
        branch=_OLD_CHILD, onto=base, offline=True, json=True
    )
    capsys.readouterr()
    with in_directory(root):
        run = run_wheresat(options, capsys)
    assert run.exit_code == Status.INDETERMINATE, (
        f"an undecidable parent incarnation is a fault, got {run.exit_code}: "
        f"{run.stderr}"
    )
