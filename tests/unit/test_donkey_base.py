"""Unit contracts for git-donkey base selection and opt-in pull selection.

Implicit base selection is the shared principal-remote default-branch discovery;
its contracts live with the module in ``tests.unit.test_remote_default``.
"""

from __future__ import annotations

import dataclasses
import typing as typ
from pathlib import Path

import pytest
from git.exc import BadName

from git_donkey import donkey
from tests import git_repo_helpers

if typ.TYPE_CHECKING:
    from git import Repo


# Exit status reserved for a command-line usage error.
_USAGE_ERROR_EXIT_CODE = 2

# The trunk the cases compare a base against. It is a commit no case's base
# resolves to, so every base that resolves at all is one that gets recorded.
_TRUNK = donkey._Trunk(ref="refs/remotes/origin/main", commit="f" * 40)


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        (donkey._PullOptions(), None),
        (donkey._PullOptions(pull_rebase=True), "--rebase"),
        (donkey._PullOptions(pull_ff=True), "--ff-only"),
    ],
)
def test_pull_mode_is_explicit(
    options: donkey._PullOptions,
    expected: str | None,
) -> None:
    """Pulling has no default mode and each opt-in selects one strategy."""
    assert donkey._pull_mode(options, no_pull=False) == expected, (
        "each option combination selects its documented mode"
    )


@pytest.mark.parametrize(
    "pull_case",
    [
        (donkey._PullOptions(pull_rebase=True, pull_ff=True), False),
        (donkey._PullOptions(pull_rebase=True), True),
        (donkey._PullOptions(pull_ff=True), True),
    ],
)
def test_conflicting_pull_options_fail_before_repository_access(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    pull_case: tuple[donkey._PullOptions, bool],
) -> None:
    """Conflicting flags are usage errors, even outside a repository."""
    options, no_pull = pull_case
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as excinfo:
        donkey.run_git_donkey("feature/test", options=options, no_pull=no_pull)
    assert excinfo.value.code == _USAGE_ERROR_EXIT_CODE, (
        "conflicting options are a usage error"
    )
    assert "mutually exclusive" in capsys.readouterr().err, (
        "the error names the conflicting options"
    )
    assert not list(tmp_path.iterdir()), (
        "the failure happens before any filesystem change"
    )


def test_no_pull_remains_a_compatible_no_op() -> None:
    """The existing no-pull option retains the new non-pulling default."""
    assert donkey._pull_mode(donkey._PullOptions(), no_pull=True) is None, (
        "an explicit no-pull retains the non-pulling default"
    )


@pytest.fixture
def repository(tmp_path: Path) -> Repo:
    """Return a fresh repository with one commit on ``main``.

    The seeding is the shared helper's, so the repository a case here is handed
    is the one the rest of the suite is handed: the commit identity is
    configured in the repository itself, so the case neither depends on nor
    writes to the runner's own Git configuration, and the branch ``Repo.init``
    started on is renamed to ``main``, so a case that reads a local branch of
    that name is answered by the fixture rather than by whatever
    ``init.defaultBranch`` happens to be set to.

    Returns
    -------
    Repo
        The repository, checked out on ``main``.

    """
    return git_repo_helpers.seed_repo(tmp_path, branch="main")


@pytest.fixture
def context(repository: Repo, tmp_path: Path) -> donkey._DonkeyContext:
    """Return a context over a fresh repository, with no remote configured."""
    return donkey._DonkeyContext(
        repo_home=repository,
        remote="origin",
        branch_to_worktree={},
        worktrees_root=tmp_path / "worktrees",
        caller_repo=repository,
    )


def test_a_base_the_repository_does_not_hold_is_not_recorded(
    context: donkey._DonkeyContext,
) -> None:
    """A base that resolves to no commit is refused by Git, not by a traceback."""
    stack = donkey._stack_context(
        context,
        trunk=_TRUNK,
        base=donkey._Base(ref="no-such-branch", commit=None),
    )

    assert stack is None, (
        "a base with no start point to freeze is one no record can be written from"
    )


def test_a_base_only_a_remote_tracking_ref_names_is_resolved(
    context: donkey._DonkeyContext,
) -> None:
    """A base that is a remote-tracking ref resolves through that ref."""
    head = context.repo_home.head.commit.hexsha
    context.repo_home.git.update_ref("refs/remotes/origin/feature", head)

    stack = donkey._stack_context(
        context,
        trunk=_TRUNK,
        base=donkey._Base(
            ref="feature",
            commit=donkey._base_commit(context, "feature"),
        ),
    )

    assert stack is not None, (
        "the branch was created from a base that exists, so the record is owed"
    )
    assert stack.parent == "feature", (
        "the parent the record names is the base the caller selected"
    )
    assert donkey._base_commit(context, "feature") == head, (
        "and the commit the record freezes is the one the remote-tracking ref names"
    )


def test_a_branch_base_wins_over_a_same_named_tag(
    context: donkey._DonkeyContext,
) -> None:
    """The commit frozen for a bare branch base is the branch, not a same-named tag.

    Git resolves a name that is both a branch and a tag to the tag, because
    ``refs/tags/`` sorts above ``refs/heads/`` for ambiguous short names. The
    base validation starts a bare name that is a local branch from
    ``refs/heads/<name>``, so the frozen commit must resolve through the same
    precedence: otherwise the record names a commit the worktree never started
    from.
    """
    repo = context.repo_home
    branch_commit = repo.head.commit.hexsha
    repo.git.branch("release")
    (Path(repo.working_tree_dir or ".") / "tagged.txt").write_text("tagged")
    repo.index.add(["tagged.txt"])
    repo.index.commit("tagged commit")
    tag_commit = repo.head.commit.hexsha
    repo.git.tag("release", tag_commit)
    repo.git.checkout("main")

    assert donkey._base_commit(context, "release") == branch_commit, (
        "a bare branch base freezes the branch's commit, not the same-named tag's"
    )


def test_a_revision_expression_is_not_read_as_a_branch_of_the_same_name(
    context: donkey._DonkeyContext,
) -> None:
    """``release~1`` is a revision expression, not a branch named ``release~1``.

    Git resolves a short name that matches a tag and a branch to the tag, and a
    local branch ``release`` must not make the expression ``release~1`` resolve
    to the branch's parent by accident. Here the branch and the tag lead to
    different parents, so the two resolutions disagree and the assertion names
    which one the frozen base uses.
    """
    repo = context.repo_home
    root = repo.head.commit.hexsha
    first = git_repo_helpers.commit_file(
        repo, Path(repo.working_tree_dir or ".") / "first.txt", "first", "First"
    )
    second = git_repo_helpers.commit_file(
        repo, Path(repo.working_tree_dir or ".") / "second.txt", "second", "Second"
    )
    repo.git.branch("release", second)
    repo.git.checkout("main")
    repo.git.reset("--hard", root)
    tagged = git_repo_helpers.commit_file(
        repo, Path(repo.working_tree_dir or ".") / "tagged.txt", "tagged", "Tagged"
    )
    repo.git.tag("release", tagged)
    repo.git.checkout("main")

    assert first != root, "the branch's parent differs from the tag's parent"

    assert donkey._base_commit(context, "release~1") == root, (
        "Git resolves release~1 through the tag's first parent, not the "
        "local branch's parent"
    )


def test_a_remote_only_branch_base_wins_over_a_same_named_tag(
    context: donkey._DonkeyContext,
) -> None:
    """A base on the principal remote is frozen before Git resolves a tag.

    A bare name that is no local branch but is available on the principal
    remote must resolve through that remote-tracking ref before the general
    revision resolution, because Git's short-name resolution can select a
    same-named tag first. Otherwise ``release``, existing only as
    ``refs/remotes/origin/release`` and a ``refs/tags/release``, freezes the
    tag and starts the new branch at a commit the caller did not mean.
    """
    repo = context.repo_home
    remote_commit = repo.head.commit.hexsha
    repo.git.update_ref("refs/remotes/origin/release", remote_commit)
    (Path(repo.working_tree_dir or ".") / "tagged.txt").write_text("tagged")
    repo.index.add(["tagged.txt"])
    repo.index.commit("tagged commit")
    tag_commit = repo.head.commit.hexsha
    repo.git.tag("release", tag_commit)
    repo.git.checkout("main")
    assert tag_commit != remote_commit, "the tag must differ for the test to bite"

    assert donkey._base_commit(context, "release") == remote_commit, (
        "a base available on the principal remote freezes the tracking ref, "
        "not a same-named tag Git would select first"
    )


def test_a_remote_only_branch_base_is_recorded(
    context: donkey._DonkeyContext,
) -> None:
    """A bare base that is only on the principal remote is a branch to record.

    Worktree creation creates a local tracking branch for such a base before
    the worktree exists, so the branch a child is cut from is a real branch and
    the birth is one the users' guide promises to record. Classifying it as
    not-a-branch would leave a qualifying non-trunk birth unrecorded.
    """
    repo = context.repo_home
    head = repo.head.commit.hexsha
    repo.git.update_ref("refs/remotes/origin/release", head)

    stack = donkey._stack_context(
        context,
        trunk=_TRUNK,
        base=donkey._resolve_base(context, "release"),
    )

    assert stack is not None, (
        "a base the run localizes from the principal remote is a branch, so a "
        "non-trunk birth from it is recorded"
    )
    assert stack.parent == "release", "and the parent is the branch it names"


def test_a_nested_remote_only_branch_base_is_recorded(
    context: donkey._DonkeyContext,
) -> None:
    """A slash in the base name is a branch component, not a ref-path refusal.

    ``release/fix`` is a branch Git accepts, and the encoding that makes a
    record's refs distinct gives it its own path, so the classification must not
    be defeated by the name's shape.
    """
    repo = context.repo_home
    head = repo.head.commit.hexsha
    repo.git.update_ref("refs/remotes/origin/release/fix", head)

    stack = donkey._stack_context(
        context,
        trunk=_TRUNK,
        base=donkey._resolve_base(context, "release/fix"),
    )

    assert stack is not None, "a nested remote-only branch base is still recorded"
    assert stack.parent == "release/fix", "and the parent keeps its whole name"


def test_a_tag_only_base_is_still_created_but_not_recorded(
    context: donkey._DonkeyContext,
) -> None:
    """A tag with no branch of any kind behind it creates a branch unrecorded."""
    repo = context.repo_home
    (Path(repo.working_tree_dir or ".") / "tagged.txt").write_text("tagged")
    repo.index.add(["tagged.txt"])
    repo.index.commit("tagged commit")
    repo.git.tag("v2")
    tag_commit = repo.head.commit.hexsha

    base = donkey._resolve_base(context, "v2")

    assert base.is_branch is False, "a tag names no branch"
    assert base.commit == tag_commit, "and resolves to the commit it names"
    assert donkey._stack_context(context, trunk=_TRUNK, base=base) is None, (
        "so no stack parent is written"
    )


def test_a_tag_base_is_created_but_not_recorded(
    context: donkey._DonkeyContext,
) -> None:
    """A tag resolves to a commit but names no branch, so no stack parent is written.

    ``refs/tags/v1`` passes the ref-component syntax check, and its commit can
    differ from the trunk's, so a record keyed only on those would store it as
    ``StackParent.branch`` — a parent a later reader would try to reconcile
    against a branch that does not exist. The base is still valid for worktree
    creation; it just describes no stack parent.
    """
    repo = context.repo_home
    (Path(repo.working_tree_dir or ".") / "tagged.txt").write_text("tagged")
    repo.index.add(["tagged.txt"])
    repo.index.commit("tagged commit")
    repo.git.tag("v1")
    tag_commit = repo.head.commit.hexsha

    stack = donkey._stack_context(
        context,
        trunk=_TRUNK,
        base=donkey._resolve_base(context, "refs/tags/v1"),
    )

    assert tag_commit != _TRUNK.commit, "the tag must be off-trunk for the test to bite"
    assert stack is None, (
        "a tag names a commit but no branch, so it is not a stack parent"
    )


def test_an_object_id_base_is_created_but_not_recorded(
    context: donkey._DonkeyContext,
) -> None:
    """A commit ID resolves to a commit but names no branch, so it is unrecorded."""
    repo = context.repo_home
    commit = repo.head.commit.hexsha

    stack = donkey._stack_context(
        context,
        trunk=_TRUNK,
        base=donkey._resolve_base(context, commit),
    )

    assert stack is None, (
        "an object ID names a commit but no branch, so it is not a stack parent"
    )


def test_a_base_named_for_the_trunk_is_still_weighed_by_commit(
    context: donkey._DonkeyContext,
) -> None:
    """A base named as the default branch is recorded when its commit differs.

    The default branch is discovered from the remote, and a local branch of that
    name is a different ref that may hold commits the remote's does not. The
    branch is then created from a commit the trunk does not have, which is what
    being stacked means here, so the record is owed rather than skipped on the
    strength of the two refs sharing a name.
    """
    head = context.repo_home.head.commit.hexsha

    stack = donkey._stack_context(
        context,
        trunk=_TRUNK,
        base=donkey._Base(ref="main", commit=head),
    )

    assert stack is not None, (
        "a base at a commit the trunk does not have is a parent to record"
    )
    assert stack.parent == "main", (
        "the parent is the name the caller selected, which is the branch they hold"
    )


def test_a_trunk_the_repository_will_not_resolve_is_not_a_trunk(
    context: donkey._DonkeyContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A trunk ref GitPython cannot read is the absence of a trunk, not a failure.

    ``Repo.commit`` reports an unresolvable revision as ``BadName`` as well as
    the ``ValueError`` and ``GitCommandError`` the two handlers around it catch,
    so the ref is planted and the read made to raise rather than the state
    provoked through Git. A trunk that cannot be read leaves the branch simply
    unrecorded, which is the contract this helper documents.
    """
    head = context.repo_home.head.commit.hexsha
    context.repo_home.git.update_ref("refs/remotes/origin/main", head)

    def unresolvable(_rev: str) -> typ.NoReturn:
        """Make the trunk read raise the way GitPython reports an unknown ref."""
        msg = "unknown revision or path not in the working tree"
        raise BadName(msg)

    monkeypatch.setattr(context.repo_home, "commit", unresolvable)

    assert donkey._local_trunk(context, default_branch="main") is None, (
        "the branch is still created, and simply goes unrecorded"
    )


def test_pull_requires_remote_before_selection(
    context: donkey._DonkeyContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject a pull even when an explicit base would otherwise resolve."""
    local = dataclasses.replace(context, remote=None)
    monkeypatch.setattr(donkey, "_load_donkey_context", lambda: (local, "main"))

    def forbidden(*_args: object) -> typ.Never:
        """Fail if validation lets the workflow reach base selection."""
        pytest.fail("Base selection must not start")

    monkeypatch.setattr(donkey, "_choose_base", forbidden)
    with pytest.raises(SystemExit) as failure:
        donkey.run_git_donkey(
            "child", "main", options=donkey._PullOptions(pull_ff=True)
        )
    assert failure.value.code == _USAGE_ERROR_EXIT_CODE, (
        "Reject the pull at the command boundary"
    )


def test_unresolvable_anchor(repository: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed detached HEAD read returns control to the command boundary."""
    repository.git.checkout("--detach")
    monkeypatch.setattr(donkey.helpers, "_resolve_commit", lambda *_args: None)
    with pytest.raises(donkey.AnchorHeadError, match="specify a base"):
        donkey._anchor_base(repository)


def test_local_start_uses_anchor(context: donkey._DonkeyContext) -> None:
    """The command can prepare a local start without touching a remote."""
    local = dataclasses.replace(context, remote=None)
    branch, base, source = donkey._prepare_start(local, "other", None)
    assert not branch, "A local-only anchor has no remote trunk"
    assert base == local.repo_home.head.reference.path, "Select the anchor ref"
    assert source is donkey._BaseSource.ANCHOR, "Report the selected source"
