"""Exercise the local-only path when no remote can name a bare checkout."""

from pathlib import Path

import pytest
from git import Repo

from git_donkey import donkey
from tests.git_repo_helpers import seed_repo
from tests.observability_helpers import RecordingRecorder

_USAGE_ERROR_EXIT_CODE = 2


@pytest.fixture
def local_bare(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repo:
    """Populate an isolated bare repository without a tracking namespace."""
    monkeypatch.setenv("HOME", str(tmp_path))
    seed = seed_repo(tmp_path / "source")
    bare = seed.clone(tmp_path / "collection/bare.git", bare=True)
    bare.delete_remote(bare.remote("origin"))
    monkeypatch.chdir(bare.git_dir)
    return bare


@pytest.mark.parametrize("base", [None, "main", ".", "HEAD"])
def test_local_creation(local_bare: Repo, base: str | None) -> None:
    """A missing remote selects local history and the container name."""
    branch = "feature/local"
    assert donkey.run_git_donkey(branch, base) == 0, "Local creation must succeed"
    root = Path.home() / ".local/state/git-donkey/worktrees/collection.worktrees"
    linked = Repo(root / branch)
    assert linked.head.commit == local_bare.head.commit, "Use the selected local tip"
    assert linked.active_branch.tracking_branch() is None, "No synthetic upstream"


def test_reuse_untracked_branch(local_bare: Repo) -> None:
    """Keep local branches usable without a tracking remote."""
    branch = local_bare.create_head("saved")
    assert donkey.run_git_donkey(branch.name) == 0, "Local reuse must succeed"
    path = Path.home() / ".local/state/git-donkey/worktrees/collection.worktrees/saved"
    with Repo(path) as linked:
        assert linked.active_branch.name == branch.name, "Check out the reused branch"
        assert linked.head.commit == branch.commit, "Reuse the existing commit"
    assert branch.tracking_branch() is None, "Preserve a local-only branch"


@pytest.mark.parametrize(
    "options",
    [donkey._PullOptions(pull_ff=True), donkey._PullOptions(pull_rebase=True)],
)
def test_reject_remote_pull(
    local_bare: Repo, options: donkey._PullOptions, capsys: pytest.CaptureFixture[str]
) -> None:
    """Reject either update mode before changing repository state."""
    before = local_bare.git.worktree("list", "--porcelain")
    with pytest.raises(SystemExit) as failure:
        donkey.run_git_donkey("topic", options=options)
    assert failure.value.code == _USAGE_ERROR_EXIT_CODE, "Report a usage error"
    assert capsys.readouterr().err == "git-donkey: 💀 cannot pull without a remote\n", (
        "Name the absent dependency"
    )
    assert "topic" not in local_bare.heads, "Fail before creating a branch"
    assert local_bare.git.worktree("list", "--porcelain") == before, (
        "Preserve worktrees"
    )


def test_missing_base(local_bare: Repo, capsys: pytest.CaptureFixture[str]) -> None:
    """A missing explicit ref names only the local lookup."""
    with pytest.raises(SystemExit) as failure:
        donkey.run_git_donkey("topic", "absent")
    assert failure.value.code == 1, "Report a missing revision"
    assert (
        capsys.readouterr().err
        == "Creating new branch 'topic' from 'absent' in a new worktree\n"
        "git-donkey: 💀 local base 'absent' not found\n"
    ), "Name only the missing local base"
    assert "topic" not in local_bare.heads, "Do not substitute HEAD"


def test_explicit_tip(local_bare: Repo, recording_recorder: RecordingRecorder) -> None:
    """A named base takes precedence over the bare anchor."""
    path = Path(local_bare.git_dir).parent / "other"
    local_bare.git.worktree("add", "-b", "other", str(path), "HEAD")
    with Repo(path) as other:
        tip = other.index.commit("Advance only other")
    assert tip != local_bare.head.commit, "Distinguish the base from HEAD"
    assert donkey.run_git_donkey("topic", "other") == 0, "Branch from other"
    path = Path.home() / ".local/state/git-donkey/worktrees/collection.worktrees/topic"
    with Repo(path) as linked:
        assert linked.head.commit == tip, "Respect the explicit base"
    assert recording_recorder.base_kinds("base_update") == ["explicit"], (
        "Record the user choice"
    )


def test_detached_anchor(
    local_bare: Repo,
    monkeypatch: pytest.MonkeyPatch,
    recording_recorder: RecordingRecorder,
) -> None:
    """A linked caller can branch from the detached anchor's own commit."""
    caller = Path(local_bare.git_dir).parent / "caller"
    local_bare.git.worktree("add", "-b", "caller", str(caller), "HEAD")
    tip = local_bare.head.commit.hexsha
    local_bare.git.update_ref("--no-deref", "HEAD", tip)
    with Repo(caller) as worktree:
        other = worktree.index.commit("Advance only the caller")
        assert other.hexsha != tip, "Distinguish the caller from the anchor"
    monkeypatch.chdir(caller)
    assert local_bare.head.is_detached, "Exercise the detached anchor"
    assert donkey.run_git_donkey("child") == 0, "Branch from the anchor"
    assert local_bare.heads.child.commit.hexsha == tip, "Use the detached commit"
    assert recording_recorder.base_kinds("base_update") == ["implicit_local_default"], (
        "Report the local default"
    )


def test_unresolved_detached_anchor(
    local_bare: Repo,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An unresolved anchor leaves all branches and worktrees intact."""
    caller = Path(local_bare.git_dir).parent / "caller"
    local_bare.git.worktree("add", "-b", "caller", str(caller), "HEAD")
    local_bare.git.update_ref("--no-deref", "HEAD", local_bare.head.commit.hexsha)
    monkeypatch.chdir(caller)
    monkeypatch.setattr(donkey.helpers, "_resolve_commit", lambda *_args: None)
    before = local_bare.git.worktree("list", "--porcelain")
    with pytest.raises(SystemExit) as failure:
        donkey.run_git_donkey("child")
    assert failure.value.code == _USAGE_ERROR_EXIT_CODE, "Reject the unresolved anchor"
    assert (
        capsys.readouterr().err
        == "git-donkey: 💀 cannot resolve bare HEAD; specify a base\n"
    ), "Explain how to supply a base"
    assert "child" not in local_bare.heads, "Do not create a branch"
    assert local_bare.git.worktree("list", "--porcelain") == before, (
        "Preserve all worktree registrations"
    )


def test_explicit_no_pull(local_bare: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    """Explicit no-pull creates the branch locally without fetching."""

    def unexpected_fetch(*_args: object) -> None:
        """Fail if the local-only path attempts a remote fetch."""
        pytest.fail("No remote is available to fetch")

    monkeypatch.setattr(donkey.helpers, "_fetch_remote", unexpected_fetch)
    tip = local_bare.head.commit
    assert donkey.run_git_donkey("offline", no_pull=True) == 0, "Allow explicit no-pull"
    path = (
        Path.home() / ".local/state/git-donkey/worktrees/collection.worktrees/offline"
    )
    with Repo(path) as linked:
        assert linked.head.commit == tip, "Use the original bare tip"
