"""Repository builders for the ``git plonk`` stack-record scenarios.

``test_git_plonk_stack_bdd.py`` needs shapes the general plonk builders do not
provide: a branch stacked on another branch (which is what ``git donkey``
records a boundary for), a recorded branch whose ref was deleted alone, a
recorded branch deleted through Git, and a tombstone aged past every retention
window. Each builder here places the parent by what the scenario is about — a
scenario whose subject is the tip a branch reached grows the parent a commit
ahead of the trunk, so the tip is a commit the boundary does not name, while a
scenario whose subject is the record itself leaves the parent at the trunk and
writes the record through the store.

The module is separate from :mod:`tests.integration.plonk_helpers` because
those shapes are a subject of their own, and because the general builders and
these together were past the repository's module-size limit. The generic
seeders — ``create_git_donkey_worktree``, ``commit_completion_marker``,
``branch_ahead_of_trunk``, and their neighbours — stay in ``plonk_helpers``,
which this module imports.
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git import Repo

from git_donkey import stack_record_git, stack_records, stack_store, stack_writes
from tests.integration.plonk_helpers import (
    PlonkStackScenario,
    _issue_marker,
    branch_ahead_of_trunk,
    commit_completion_marker,
    commit_in_worktree,
    create_git_donkey_worktree,
    create_stacked_git_donkey_worktree,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    import pytest

# The instant a stack-record scenario ages a tombstone to. Any date before the
# default retention window would do; this one is old enough that no window these
# suites configure can reach it, and explicit so the assertion cannot drift with
# the clock.
_TOMBSTONE_WRITTEN_ON = "2020-01-01T00:00:00 +0000"


def _captured(scenario: PlonkStackScenario, branch_name: str) -> PlonkStackScenario:
    """Return ``scenario`` holding ``branch_name``'s tip and record as it was.

    Parameters
    ----------
    scenario : PlonkStackScenario
        Scenario to fill in.
    branch_name : str
        Branch whose tip and record are read before the run.

    Returns
    -------
    PlonkStackScenario
        The scenario, with the tip and record the run must be judged against.

    """
    return dataclasses.replace(
        scenario,
        tip=scenario.repo.heads[branch_name].commit.hexsha,
        record=stack_store.GitStackRecordReader(scenario.repo).read(branch_name),
    )


def stacked_completed_worktree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    parent: str,
    branch: str,
) -> PlonkStackScenario:
    """Create a completed worktree for a branch stacked on ``parent``.

    The branch is committed to after its worktree is created, so the tip it
    holds when a sweep runs is a commit past the boundary its record names. Only
    that order makes the scenario about the tip: a branch left at its boundary
    would be preserved no matter which of the two a tombstone named.

    Parameters
    ----------
    tmp_path : Path
        Directory the working repository and its remote are created under.
    monkeypatch : pytest.MonkeyPatch
        Patcher used to enter the working repository for the test's duration.
    parent : str
        Branch the completed branch is cut from.
    branch : str
        Completed branch whose worktree the scenario builds.

    Returns
    -------
    PlonkStackScenario
        The seeded scenario, with the branch's tip and record captured.

    """
    from tests.integration.conftest import _setup_repo

    local_path, _remote_path = _setup_repo(tmp_path)
    monkeypatch.chdir(local_path)
    branch_ahead_of_trunk(local_path, parent)
    create_stacked_git_donkey_worktree(local_path, branch, parent)
    scenario = PlonkStackScenario(
        local_path=local_path,
        completed_branch=branch,
        parent=parent,
    )
    commit_in_worktree(scenario, branch, f"work on {branch}")
    commit_completion_marker(local_path, _issue_marker(branch))
    return _captured(scenario, branch)


def trunk_completed_worktree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    branch: str,
) -> PlonkStackScenario:
    """Create a completed worktree for a branch created from the trunk.

    ``branch`` is created from the trunk, so INV-11 records nothing for it: the
    case a sweep still has to preserve, because a surviving child needs the tip
    its parent reached. The commit made in the worktree is what gives that tip
    something to say, and a scenario stacks a child on it afterwards with
    ``create_stacked_git_donkey_worktree``, which does not move the branch.

    Parameters
    ----------
    tmp_path : Path
        Directory the working repository and its remote are created under.
    monkeypatch : pytest.MonkeyPatch
        Patcher used to enter the working repository for the test's duration.
    branch : str
        Completed trunk-based branch whose worktree the scenario builds.

    Returns
    -------
    PlonkStackScenario
        The seeded scenario, with the branch's tip and record captured.

    """
    from tests.integration.conftest import _setup_repo

    local_path, _remote_path = _setup_repo(tmp_path)
    monkeypatch.chdir(local_path)
    create_git_donkey_worktree(local_path, branch)
    scenario = PlonkStackScenario(local_path=local_path, completed_branch=branch)
    commit_in_worktree(scenario, branch, f"work on {branch}")
    commit_completion_marker(local_path, _issue_marker(branch))
    return _captured(scenario, branch)


def _recorded_branch(local_path: Path, branch: str, parent: str) -> str:
    """Create ``branch``, record it as ``parent``'s child, and return its tip.

    The record is written through the store the commands write through, so the
    fixture is the artefact a birth would have left and not a hand-built
    approximation of one. It is written after the branch has moved, because a
    record's ``recordedFrom`` is evidence about a branch that moved: a tip equal
    to the boundary records nothing the anchor does not.

    Parameters
    ----------
    local_path : Path
        Working repository to create and record the branch in.
    branch : str
        Branch to create and describe.
    parent : str
        Branch to name as the created branch's stack parent.

    Returns
    -------
    str
        The commit the created branch was left at.

    """
    repo = Repo(local_path)
    repo.git.checkout("main")
    repo.git.branch(parent, "main")
    base = repo.head.commit.hexsha
    tip = branch_ahead_of_trunk(local_path, branch)
    stack_writes.GitStackRecordWriter(repo).create(
        stack_records.StackRecord(
            branch=branch,
            parent=stack_records.StackParent(branch=parent, pull_request=None),
            base=base,
            recorded_from=tip,
            evidence=stack_records.EVIDENCE_BIRTH,
        )
    )
    return tip


def _orphan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    identity: tuple[str, str],
    *,
    delete: cabc.Callable[[Repo, str], None],
) -> PlonkStackScenario:
    """Create a recorded branch, apply ``delete``, and return it as an orphan.

    The two orphan routes differ only in how the branch goes — a ref deletion
    leaves the record's configuration intact, a branch deletion takes it with
    the ref — so the scaffold is shared and the deletion is the caller's. That
    keeps the two scenarios' difference the thing a reader compares, rather than
    a pair of near-identical function bodies.

    Parameters
    ----------
    tmp_path : Path
        Directory the working repository and its remote are created under.
    monkeypatch : pytest.MonkeyPatch
        Patcher used to enter the working repository for the test's duration.
    identity : tuple[str, str]
        The branch to delete and the branch it was recorded as a child of.
    delete : collections.abc.Callable[[Repo, str], None]
        How to delete the branch, given the repository and the branch name.

    Returns
    -------
    PlonkStackScenario
        The seeded scenario, naming ``branch`` as its orphan.

    """
    from tests.integration.conftest import _setup_repo

    branch, parent = identity
    local_path, _remote_path = _setup_repo(tmp_path)
    monkeypatch.chdir(local_path)
    tip = _recorded_branch(local_path, branch, parent)
    delete(Repo(local_path), branch)
    return PlonkStackScenario(
        local_path=local_path,
        completed_branch=branch,
        parent=parent,
        tip=tip,
        orphan=branch,
    )


def orphan_by_ref_deletion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    branch: str,
    parent: str,
) -> PlonkStackScenario:
    """Create a recorded branch, then delete the ref alone.

    ``git update-ref -d`` removes ``refs/heads/<branch>`` and nothing else, so
    the record outlives the branch it describes — the only route by which a
    deleted branch is still rescuable, and so the only route by which a sweep
    can produce a tombstone.

    Parameters
    ----------
    tmp_path : Path
        Directory the working repository and its remote are created under.
    monkeypatch : pytest.MonkeyPatch
        Patcher used to enter the working repository for the test's duration.
    branch : str
        Recorded branch to delete.
    parent : str
        Branch the deleted branch was recorded as a child of.

    Returns
    -------
    PlonkStackScenario
        The seeded scenario, naming ``branch`` as its orphan.

    """
    return _orphan(
        tmp_path,
        monkeypatch,
        (branch, parent),
        delete=lambda repo, name: repo.git.update_ref("-d", f"refs/heads/{name}"),
    )


def orphan_by_branch_deletion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    branch: str,
    parent: str,
) -> PlonkStackScenario:
    """Create a recorded branch, then delete it through Git alone.

    ``git branch -D`` destroys the whole ``branch.<name>`` configuration
    section, so the tip the record carried dies with the branch it described:
    the sweep can clear this orphan, but there is nothing left for it to
    preserve. A scenario asserting the two orphans are reported apart needs both
    routes, because the report they must not share is the report of a rescue.

    Parameters
    ----------
    tmp_path : Path
        Directory the working repository and its remote are created under.
    monkeypatch : pytest.MonkeyPatch
        Patcher used to enter the working repository for the test's duration.
    branch : str
        Recorded branch to delete.
    parent : str
        Branch the deleted branch was recorded as a child of.

    Returns
    -------
    PlonkStackScenario
        The seeded scenario, naming ``branch`` as its orphan.

    Notes
    -----
    The ``git branch -D`` this uses is the one plonk's own hard mode replaces
    with a conditional ref deletion; what is shared between the two is only
    that the branch, and whatever its configuration held, is gone.

    """
    return _orphan(
        tmp_path,
        monkeypatch,
        (branch, parent),
        delete=lambda repo, name: repo.git.branch("-D", name),
    )


def aged_tombstone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    branch: str,
) -> PlonkStackScenario:
    """Create a tombstone for a deleted branch, written before any window.

    A tombstone's age is read from the reflog entry of its ref, so ageing that
    entry is what makes an artefact written now look like one written years ago.
    The branch goes afterwards, because a tombstone is what a deleted branch
    leaves behind rather than something a live branch holds.

    Parameters
    ----------
    tmp_path : Path
        Directory the working repository and its remote are created under.
    monkeypatch : pytest.MonkeyPatch
        Patcher used to enter the working repository for the test's duration.
    branch : str
        Branch to delete, leaving its tombstone behind.

    Returns
    -------
    PlonkStackScenario
        The seeded scenario, with the tombstone's commit captured as its tip.

    """
    from tests.integration.conftest import _setup_repo

    local_path, _remote_path = _setup_repo(tmp_path)
    monkeypatch.chdir(local_path)
    tip = branch_ahead_of_trunk(local_path, branch)
    repo = Repo(local_path)
    repo.git.update_ref(
        "--create-reflog",
        stack_record_git.tombstone_ref_path(branch),
        tip,
        env={"GIT_COMMITTER_DATE": _TOMBSTONE_WRITTEN_ON},
    )
    repo.git.branch("-D", branch)
    # No ``orphan``: this scenario starts from a tombstone with no record
    # behind it, so there is no record for a sweep to rescue and nothing an
    # orphan-rescue assertion could hold it to.
    return PlonkStackScenario(
        local_path=local_path,
        completed_branch=branch,
        tip=tip,
    )
