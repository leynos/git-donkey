"""Exercise the local-only path when no remote can name a bare checkout."""

from pathlib import Path

import pytest
from git import Repo

from git_donkey import donkey
from tests.git_repo_helpers import seed_repo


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
    assert branch.tracking_branch() is None, "Preserve a local-only branch"


def test_reject_remote_pull(local_bare: Repo) -> None:
    """An explicit pull cannot be satisfied without a remote."""
    with pytest.raises(SystemExit, match="2"):
        donkey.run_git_donkey("topic", options=donkey._PullOptions(pull_ff=True))
    assert "topic" not in local_bare.heads, "Fail before creating a branch"


def test_detached_anchor(local_bare: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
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
