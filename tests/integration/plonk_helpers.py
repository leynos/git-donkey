"""Repository builders shared by the ``git plonk`` integration suites.

The BDD scenarios bound in the ``test_git_plonk_*_bdd.py`` modules and the
direct regression tests in ``test_git_plonk_trunk_history.py`` compose the same
temporary repository: a ``git donkey`` worktree per issue branch, completion
markers committed on trunk, and the dirt that decides whether a sweep may remove
a worktree. Keeping that vocabulary in one place means a change to how a
scenario is seeded cannot leave the suites asserting against differently built
repositories.

The stack-record scenarios in ``test_git_plonk_stack_bdd.py`` compose shapes
that live in :mod:`tests.integration.plonk_stack_helpers`, which imports the
generic seeders from here: a branch stacked on another branch, a record whose
ref or branch was deleted, and a tombstone aged past every window. The split is
the seam between building a repository and describing what survived in it.
"""

from __future__ import annotations

import dataclasses
import os
import typing as typ
from pathlib import Path

from git import Repo

from git_donkey import donkey, plonk_policy, stack_record_git, stack_records
from tests.git_repo_helpers import configure_repo
from tests.output_assertions import require_stream

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    import pytest

# The tracked seed file the dirt helpers edit, and the content each edit leaves
# behind. Both kinds of dirt are uncommitted work, so both must keep their
# worktree and its branch.
TRACKED_FILE = "README.md"
MODIFIED_CONTENT = "edited in the worktree"
STAGED_CONTENT = "staged in the worktree"


@dataclasses.dataclass(slots=True)
class PlonkScenario:
    """Repository state shared by BDD steps and direct regression tests.

    Attributes
    ----------
    local_path : Path
        Working checkout the sweep runs from.
    completed_branch : str
        Branch whose worktree carries a completion marker.
    active_branch : str | None
        Branch of the worktree a scenario invokes the sweep from, when the
        scenario cares which worktree that is.
    dirty_branch : str | None
        Second completed branch, used by scenarios that compare a clean
        worktree with one holding uncommitted work.
    exit_code : int | str | None
        Exit code the recorded run returned, or the code it exited with.
    stdout : str
        Standard output the recorded run produced.
    mode : str
        Mode of the recorded run as the report header spells it, such as
        ``"hard dry-run"``.
    known_worktrees : tuple[Path, ...]
        Worktree paths Git reported before the recorded run, in its listing
        order. A sweep removes worktrees, so the order a report used can only
        be read before it runs.
    stderr : str
        Standard error the recorded run produced.

    """

    local_path: Path
    completed_branch: str
    active_branch: str | None = None
    dirty_branch: str | None = None
    exit_code: int | str | None = None
    mode: str = ""
    known_worktrees: tuple[Path, ...] = ()
    stdout: str = ""
    stderr: str = ""

    @property
    def worktree_root(self) -> Path:
        """The git-donkey worktree root for the scenario repository."""
        return self.local_path.parent / f"{self.local_path.name}.worktrees"

    def worktree_path(self, branch_name: str) -> Path:
        """Return the expected worktree path for ``branch_name``."""
        return self.worktree_root / branch_name


@dataclasses.dataclass(slots=True)
class PlonkStackScenario:
    """Repository state shared by the stack-record cleanup scenarios.

    It is a record of its own rather than a :class:`PlonkScenario` subclass:
    the mutable run-tracking fields that base carries are never set here, and a
    frozen dataclass cannot inherit from a mutable one.

    Attributes
    ----------
    local_path : Path
        Working checkout the scenario runs in.
    completed_branch : str
        Completed branch whose worktree the scenario builds.
    parent : str | None
        Branch a stacked branch was cut from, when the scenario has one.
    tip : str | None
        Commit the completed branch named before the run. It is captured by the
        builder because the run is what deletes the branch naming it, and a
        tombstone can only be checked against a tip read while it still existed.
    orphan : str | None
        Branch whose record outlived it, when the scenario starts from a record
        rather than from a worktree.
    record : stack_records.RecordResult | None
        What the completed branch's record reconciled to before the run, so a
        scenario can assert that a run left it alone.

    """

    local_path: Path
    completed_branch: str
    parent: str | None = None
    tip: str | None = None
    orphan: str | None = None
    record: stack_records.RecordResult | None = None

    @property
    def worktree_root(self) -> Path:
        """The git-donkey worktree root for the scenario repository."""
        return self.local_path.parent / f"{self.local_path.name}.worktrees"

    def worktree_path(self, branch_name: str) -> Path:
        """Return the expected worktree path for ``branch_name``."""
        return self.worktree_root / branch_name

    @property
    def repo(self) -> Repo:
        """The primary working checkout of the scenario repository."""
        return Repo(self.local_path)

    def ref_commit(self, ref: str) -> str | None:
        """Return the commit ``ref`` names, or ``None`` when it does not exist."""
        value = self.repo.git.rev_parse(
            "--verify", "--quiet", ref, with_exceptions=False
        )
        return str(value).strip() or None

    def tombstone(self, branch_name: str) -> str | None:
        """Return the commit the tombstone for ``branch_name`` names, if any."""
        return self.ref_commit(stack_record_git.tombstone_ref_path(branch_name))

    def anchor(self, branch_name: str) -> str | None:
        """Return the commit the stack-base anchor for ``branch_name`` names."""
        return self.ref_commit(stack_record_git.base_ref_path(branch_name))


@dataclasses.dataclass(frozen=True, slots=True)
class RunResult:
    """Exit code and output streams one recorded invocation produced.

    Attributes
    ----------
    exit_code : int | str | None
        Code the invocation returned, or the code it exited with.
    stdout : str
        Standard output the invocation produced.
    stderr : str
        Standard error the invocation produced.

    """

    exit_code: int | str | None
    stdout: str
    stderr: str


def capture_run(
    capsys: pytest.CaptureFixture[str],
    call: cabc.Callable[[], int | None],
) -> RunResult:
    """Run ``call``, recording whether it returned or exited and what it wrote.

    The capture is drained before the call so setup output cannot be mistaken
    for the invocation's own report. Draining again afterwards bounds the
    recorded streams to what the call itself wrote.

    Parameters
    ----------
    capsys : pytest.CaptureFixture[str]
        Capture fixture the run's output is read from.
    call : cabc.Callable[[], int | None]
        Invocation to run, such as ``plonk.run_git_plonk(hard=True)``.

    Returns
    -------
    RunResult
        The recorded exit code and output streams.

    """
    capsys.readouterr()
    exit_code: int | str | None = None
    try:
        exit_code = call()
    except SystemExit as exc:
        exit_code = exc.code
    finally:
        captured = capsys.readouterr()
    return RunResult(exit_code, captured.out, captured.err)


def capture_plonk_run(
    scenario: PlonkScenario,
    capsys: pytest.CaptureFixture[str],
    call: cabc.Callable[[], int | None],
) -> None:
    """Run a ``git plonk`` invocation, recording its exit code and streams.

    A workflow that returns a code and a CLI entry point that exits are both
    recorded rather than raised, so a scenario states the exit code it expects
    in its ``Then`` steps. The worktree listing is read before the call because
    a sweep removes worktrees, so the order a report used can only be captured
    beforehand.

    Parameters
    ----------
    scenario : PlonkScenario
        Scenario collecting the result.
    capsys : pytest.CaptureFixture[str]
        Capture fixture the run's output is read from.
    call : cabc.Callable[[], int | None]
        Invocation to run, such as ``plonk.run_git_plonk(hard=True)``.

    """
    scenario.known_worktrees = tuple(worktree_order(scenario.local_path))
    result = capture_run(capsys, call)
    scenario.exit_code = result.exit_code
    scenario.stdout = result.stdout
    scenario.stderr = result.stderr


def github_cli_calls() -> list[str]:
    """Return the GitHub CLI invocations the recording ``gh`` stub has seen."""
    log_path = os.environ.get("GH_STUB_LOG")
    if not log_path:
        return []
    path = Path(log_path)
    if not path.is_file():
        return []
    return path.read_text(encoding="utf-8").splitlines()


@dataclasses.dataclass(frozen=True, slots=True)
class ReportMode:
    """How a recorded plonk invocation's report should be interpreted.

    Attributes
    ----------
    label : str
        Mode as the summary header spells it, such as ``"hard dry-run"``.
    expect_github_lookup : bool
        Whether the scenario expects the GitHub fallback to run.

    """

    label: str
    expect_github_lookup: bool = False


def _report_mode(mode: str | ReportMode) -> ReportMode:
    """Return ``mode`` as a ReportMode."""
    return mode if isinstance(mode, ReportMode) else ReportMode(mode)


def record_plonk_run(
    scenario: PlonkScenario,
    capsys: pytest.CaptureFixture[str],
    mode: str | ReportMode,
    call: cabc.Callable[[], int | None],
) -> None:
    """Run a ``git plonk`` invocation that must succeed and record its report.

    The mode is stored in the form the summary header spells it, so a scenario
    can build the exact expected report without repeating how the header is
    punctuated. A successful sweep reports through its summary alone, so any
    standard error or non-zero exit code fails here rather than being absorbed
    by a looser assertion. A local-remote scenario must not reach the GitHub
    fallback at all, so the recording ``gh`` stub is asserted untouched unless
    the scenario opts in through :class:`ReportMode`.

    Parameters
    ----------
    scenario : PlonkScenario
        Scenario collecting the result.
    capsys : pytest.CaptureFixture[str]
        Capture fixture the run's output is read from.
    mode : str | ReportMode
        Mode as the summary header spells it, such as ``"hard dry-run"``, or a
        :class:`ReportMode` that also states whether the GitHub fallback is
        expected.
    call : cabc.Callable[[], int | None]
        Invocation to run, such as ``plonk.run_git_plonk(hard=True)``.

    Raises
    ------
    AssertionError
        If the sweep exits non-zero, writes to standard error, or invokes the
        GitHub CLI when the scenario did not expect it.

    """
    report_mode = _report_mode(mode)
    scenario.mode = report_mode.label
    capture_plonk_run(scenario, capsys, call)
    require_stream(scenario.stderr, "", context="git plonk stderr")
    if scenario.exit_code != 0:
        msg = (
            f"expected {report_mode.label} git plonk to succeed, "
            f"got exit code {scenario.exit_code!r}"
        )
        raise AssertionError(msg)
    if not report_mode.expect_github_lookup and github_cli_calls():
        msg = (
            "expected a local-remote scenario not to invoke the GitHub CLI, but it did"
        )
        raise AssertionError(msg)


def removal_entry(worktree_path: Path, label: str) -> str:
    """Build the report line naming ``worktree_path`` and its evidence.

    Parameters
    ----------
    worktree_path : Path
        Worktree the sweep removed or plans to remove.
    label : str
        Evidence phrase the report appends in parentheses.

    Returns
    -------
    str
        The report line, without its trailing newline.

    """
    return f"- {worktree_path} ({label})"


def marker_for_branch(branch_name: str) -> str:
    """Return the completion marker ``branch_name`` implies.

    Returns
    -------
    str
        The parenthesised marker the branch name encodes.

    Raises
    ------
    AssertionError
        If the branch follows no recognized marker convention.

    """
    marker = plonk_policy.completion_marker_for_branch(branch_name)
    if marker is None:
        msg = f"expected {branch_name} to imply a completion marker"
        raise AssertionError(msg)
    return marker


def marker_removal_entry(worktree_path: Path, branch_name: str) -> str:
    """Build the report line for a removal completed by a history marker."""
    return removal_entry(
        worktree_path,
        f"completed by marker {marker_for_branch(branch_name)}",
    )


# A skipped or unverified worktree line has the same shape as a removal
# line: the path followed by its parenthesised reason.
skipped_entry = removal_entry
unverified_entry = removal_entry


def worktree_order(local_path: Path) -> list[Path]:
    """Return the worktree paths in the order Git reports them.

    ``git plonk`` walks ``git worktree list --porcelain``, so a report that
    names several worktrees orders them the same way. Deriving that order from
    Git keeps a multi-entry expectation independent of the order the scenario
    happened to create its worktrees in.

    Parameters
    ----------
    local_path : Path
        Repository whose worktree registration is read.

    Returns
    -------
    list[Path]
        Absolute worktree paths, in Git's report order.

    """
    porcelain = Repo(local_path).git.worktree("list", "--porcelain")
    return [
        Path(line.removeprefix("worktree "))
        for line in porcelain.splitlines()
        if line.startswith("worktree ")
    ]


def commit_completion_marker(local_path: Path, marker: str) -> None:
    """Commit a completion marker on ``main`` without changing worktree content.

    Parameters
    ----------
    local_path : Path
        Working repository to commit and push the marker in.
    marker : str
        Completion marker the trunk history must carry, such as ``(#123)``.

    """
    repo = Repo(local_path)
    repo.git.checkout("main")
    marker_name = marker.removeprefix("(").removesuffix(")").replace("#", "issue-")
    marker_path = local_path / f"completion-{marker_name}.txt"
    marker_path.write_text(marker)
    repo.index.add([marker_path.as_posix()])
    repo.index.commit(f"Complete work {marker}")
    repo.remote("origin").push("main")


def _issue_marker(branch_name: str) -> str:
    """Return the completion marker trunk history carries for ``branch_name``."""
    number = branch_name.removeprefix("issue-").split("-", 1)[0]
    return f"(#{number})"


def commit_ignore_rule(local_path: Path, rule: str) -> None:
    """Commit ``rule`` to the repository's ``.gitignore`` on ``main``.

    The rule must be committed before a worktree is created, so the worktree
    inherits it and the ignored path is genuinely ignored in both checkouts.

    Parameters
    ----------
    local_path : Path
        Working repository to commit and push the rule in.
    rule : str
        Ignore rule to commit.

    """
    repo = Repo(local_path)
    repo.git.checkout("main")
    ignore_path = local_path / ".gitignore"
    ignore_path.write_text(f"{rule}\n")
    repo.index.add([ignore_path.as_posix()])
    repo.index.commit("Ignore generated build output")
    repo.remote("origin").push("main")


def create_git_donkey_worktree(local_path: Path, branch_name: str) -> None:
    """Create a git-donkey worktree in ``local_path`` for ``branch_name``.

    Parameters
    ----------
    local_path : Path
        Working repository to create the worktree in.
    branch_name : str
        Issue branch, and worktree directory name, to create.

    Raises
    ------
    AssertionError
        If ``git donkey`` fails to create the worktree.

    """
    repo = Repo(local_path)
    repo.git.checkout("main")
    exit_code = donkey.run_git_donkey(branch_name, no_pull=True)
    if exit_code != 0:
        msg = f"expected git donkey to create {branch_name}"
        raise AssertionError(msg)


def create_stacked_git_donkey_worktree(
    local_path: Path, branch_name: str, base: str
) -> None:
    """Create a git-donkey worktree for ``branch_name`` stacked on ``base``.

    Naming a base other than the trunk is what makes the branch stacked: the
    boundary the worktree is cut at is recorded, because it is a commit the
    trunk does not already name (INV-11).

    Parameters
    ----------
    local_path : Path
        Working repository to create the worktree in.
    branch_name : str
        Issue branch, and worktree directory name, to create.
    base : str
        Branch to cut the new branch from.

    Raises
    ------
    AssertionError
        If ``git donkey`` fails to create the worktree.

    """
    repo = Repo(local_path)
    repo.git.checkout("main")
    exit_code = donkey.run_git_donkey(branch_name, base, no_pull=True)
    if exit_code != 0:
        msg = f"expected git donkey to create {branch_name} from {base}"
        raise AssertionError(msg)


def branch_ahead_of_trunk(local_path: Path, branch_name: str) -> str:
    """Create ``branch_name`` one commit ahead of ``main``; return its tip.

    The commit is what a scenario about a stacked branch turns on: a branch
    created at the trunk commit is not stacked, however it is named, so its
    tip differs from the trunk's only once it has moved.

    Parameters
    ----------
    local_path : Path
        Working repository to create the branch in.
    branch_name : str
        Branch to create off ``main`` and commit to.

    Returns
    -------
    str
        The commit the branch was left at.

    """
    from tests.integration.donkey_helpers import seed_repo

    repo = Repo(local_path)
    repo.git.checkout("main")
    repo.git.branch(branch_name, "main")
    repo.git.checkout(branch_name)
    seed_repo(repo, f"{branch_name}.txt", f"work on {branch_name}")
    tip = repo.head.commit.hexsha
    repo.git.checkout("main")
    return tip


def edit_tracked_file(
    scenario: PlonkScenario,
    branch_name: str,
    content: str,
) -> Path:
    """Write ``content`` over the tracked seed file in ``branch_name``'s worktree.

    Parameters
    ----------
    scenario : PlonkScenario
        Scenario whose worktree holds the file to edit.
    branch_name : str
        Branch whose worktree to edit.
    content : str
        Content to leave in the tracked file.

    Returns
    -------
    Path
        The edited file.

    """
    readme = scenario.worktree_path(branch_name) / TRACKED_FILE
    readme.write_text(content)
    return readme


def stage_tracked_change(
    scenario: PlonkScenario,
    branch_name: str,
    content: str,
) -> None:
    """Stage an edit to the tracked seed file in ``branch_name``'s worktree.

    Parameters
    ----------
    scenario : PlonkScenario
        Scenario whose worktree holds the file to stage.
    branch_name : str
        Branch whose worktree to stage the change in.
    content : str
        Content to leave in the staged file.

    """
    readme = edit_tracked_file(scenario, branch_name, content)
    Repo(readme.parent).index.add([readme.as_posix()])


def merge_commit_on_trunk(local_path: Path, subject: str) -> None:
    """Create a real two-parent merge on ``main`` and push it to ``origin``.

    The scenario needs an actual merge commit, not a one-parent commit whose
    subject merely looks like one, because merge evidence requires two parents.

    Parameters
    ----------
    local_path : Path
        Working repository to merge in and push from.
    subject : str
        Subject line of the merge commit, such as the classic GitHub merge
        syntax naming a branch.

    """
    repo = Repo(local_path)
    repo.git.checkout("main")
    repo.git.checkout("-b", "merge-source", "main")
    sequence = sum(1 for _ in repo.iter_commits("main"))
    source_path = local_path / f"merge-source-{sequence}.txt"
    source_path.write_text(subject)
    repo.index.add([source_path.as_posix()])
    repo.index.commit("Side work for merge")
    repo.git.checkout("main")
    repo.git.merge("merge-source", "--no-ff", "-m", subject)
    repo.git.branch("-D", "merge-source")
    repo.remote("origin").push("main")


def commit_message_on_branch(
    local_path: Path,
    branch_name: str,
    message: str,
) -> None:
    """Commit ``message`` on ``branch_name`` and push it to ``origin``.

    The commit body is written verbatim, so a scenario can place a completion
    marker anywhere in it rather than only in the subject line.

    Parameters
    ----------
    local_path : Path
        Working repository to commit and push the message in.
    branch_name : str
        Existing local branch to commit on.
    message : str
        Full commit message, including any completion marker the trunk history
        must carry.

    """
    repo = Repo(local_path)
    repo.git.checkout(branch_name)
    # Name the file after the branch's commit count so repeated calls on one
    # branch never collide, and each commit changes the tree.
    sequence = sum(1 for _ in repo.iter_commits(branch_name))
    commit_path = local_path / f"trunk-commit-{sequence}.txt"
    commit_path.write_text(message)
    repo.index.add([commit_path.as_posix()])
    repo.index.commit(message)
    repo.remote("origin").push(branch_name)


def advertise_remote_default(
    local_path: Path,
    remote_path: Path,
    branch_name: str,
) -> None:
    """Advertise ``branch_name`` as the bare remote's default branch.

    The branch is created from ``main`` on both the remote and the local
    repository, so a scenario can commit trunk history on it while ``main``
    stays behind. The bare remote's symbolic ``HEAD`` is the advertisement both
    ``git donkey`` and ``git plonk`` resolve trunk through.

    Parameters
    ----------
    local_path : Path
        Working repository holding ``main`` and the ``origin`` remote.
    remote_path : Path
        Bare remote whose symbolic ``HEAD`` is repointed.
    branch_name : str
        Branch to create and advertise.

    """
    repo = Repo(local_path)
    repo.git.push("origin", f"main:refs/heads/{branch_name}")
    repo.git.branch(branch_name, "main")
    Repo(remote_path).git.symbolic_ref("HEAD", f"refs/heads/{branch_name}")


def stop_advertising_default_branch(remote_path: Path) -> None:
    """Point the bare remote's ``HEAD`` at a branch that does not exist.

    ``git ls-remote --symref`` then reports no ``ref:`` line at all, which is
    how a remote that advertises no default branch looks to the commands.

    Parameters
    ----------
    remote_path : Path
        Bare remote whose symbolic ``HEAD`` is repointed.

    """
    Repo(remote_path).git.symbolic_ref("HEAD", "refs/heads/missing")


def push_marker_from_clone(
    remote_path: Path,
    clone_path: Path,
    marker: str,
) -> None:
    """Push a completion marker to the bare remote from a separate clone.

    The marker reaches the remote without passing through the repository under
    test, so that repository only learns about it if the command fetches trunk
    itself.

    Parameters
    ----------
    remote_path : Path
        Bare remote to clone and push to.
    clone_path : Path
        Directory to create the second clone in.
    marker : str
        Completion marker the trunk history must carry, such as ``(#123)``.

    """
    clone = Repo.clone_from(remote_path.as_posix(), clone_path.as_posix())
    configure_repo(clone)
    branch_name = clone.active_branch.name
    marker_path = clone_path / "completion-from-clone.txt"
    marker_path.write_text(marker)
    clone.index.add([marker_path.as_posix()])
    clone.index.commit(f"Complete work {marker}")
    clone.remote("origin").push(branch_name)


def commit_in_worktree(
    scenario: PlonkScenario | PlonkStackScenario,
    branch_name: str,
    message: str,
) -> None:
    """Commit a new file inside ``branch_name``'s worktree, leaving it clean.

    The commit advances the branch beyond trunk without leaving uncommitted
    work behind, so the worktree is still one Git would discard unprompted.

    Parameters
    ----------
    scenario : PlonkScenario | PlonkStackScenario
        Scenario whose worktree receives the commit.
    branch_name : str
        Branch whose worktree to commit in.
    message : str
        Commit message to use, also written into the committed file.

    """
    worktree_path = scenario.worktree_path(branch_name)
    repo = Repo(worktree_path)
    commit_path = worktree_path / "worktree-work.txt"
    commit_path.write_text(message)
    repo.index.add([commit_path.as_posix()])
    repo.index.commit(message)
