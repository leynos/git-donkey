"""The Git port's diff and patch reads against repositories Git built.

Three of the port's reads are not questions about a commit's content but about
how Git is asked for it, and a double would state the writer's belief rather
than Git's answer. A configured ``textconv`` converter renders a blob's text
before a diff is computed, so two revisions that differ can compare equal when
the converter maps both to one rendering; a patch comparison that saw that
empty diff would read a real change as no change. The read is asked against a
repository whose converter does exactly that, and the answer is asserted to be
the stored content's patch rather than the display conversion's.

The second case is a failure rather than an answer. The patch identifier is
computed by staging a diff in a temporary file, and a full disk there is not a
question about the repository at all — it is a fault the deep scan's change
pass has to catch so that it keeps the tree matches it already read. The
failure is injected at the one call the port makes rather than by filling a
disk, because the point is which exception the port raises and not how the
storage failed.

The third case is about the repository changing under the port. This module
reads nothing that writes, but another process — a fetch with a depth, a
``git clone`` finishing beside it — can make the repository shallow between
two reads, and a shallowness answer remembered from before that turns a
truncated listing into a complete one. The first read is taken while the
repository is full, then a graft is written behind the port's back, and the
next listing is asserted to be refused rather than believed.

Usage
-----
Run this module directly with pytest::

    python -m pytest -k test_wheresat_diff_reads -q
"""

from __future__ import annotations

import typing as typ
from pathlib import Path
from unittest import mock

import pytest

from git_donkey import wheresat_diffs, wheresat_graph
from git_donkey.wheresat_errors import ShallowHistoryError, WheresatGraphError
from tests import git_repo_helpers

if typ.TYPE_CHECKING:
    from git import Repo

pytestmark = pytest.mark.timeout(120)

_BLOB: typ.Final = "sample.bin"
"""File whose two revisions the converter renders identically."""

_ATTRIBUTES: typ.Final = ".gitattributes"
"""File that tells Git which conversion applies to the blob."""

_CONVERTER: typ.Final = "sed s/[0-9]//g"
"""Conversion that drops every digit, so ``v1`` and ``v2`` both render as ``v``."""


def _converted_repo(tmp_path: Path) -> tuple[Repo, str, str]:
    """Build a repository whose two blob revisions differ but render the same.

    Returns
    -------
    tuple[Repo, str, str]
        The repository, the commit before the change, and the commit after it.

    """
    repo_path = tmp_path / "repo"
    repo = git_repo_helpers.seed_repo(repo_path)
    before = git_repo_helpers.commit_file(repo, repo_path / _BLOB, "v1", "One")
    after = git_repo_helpers.commit_file(repo, repo_path / _BLOB, "v2", "Two")
    repo.git.config("diff.sample.textconv", _CONVERTER)
    git_repo_helpers.commit_file(
        repo, repo_path / _ATTRIBUTES, f"{_BLOB} diff=sample", "Apply the conversion"
    )
    return repo, before, after


def test_a_patch_comparison_ignores_a_configured_conversion(tmp_path: Path) -> None:
    """Two revisions that differ are different however a converter renders them.

    ``--no-ext-diff`` keeps a configured external diff out of the pipeline but
    not ``textconv``, which replaces the blob text before the diff is computed.
    A converter that maps both revisions to one rendering produces an empty
    diff, and a patch comparison that read it would report that a range changed
    nothing when it changed the stored content. ``--no-textconv`` makes the
    comparison read the content rather than the display.
    """
    repo, before, after = _converted_repo(tmp_path)

    shown = repo.git.diff(
        "--no-ext-diff", "--no-color", before, after, with_extended_output=True
    )
    assert "v1" not in str(shown[1]), (
        "the converter should hide the change from a plain diff, so the case "
        "exercises the conversion rather than a Git default"
    )

    graph = wheresat_graph.GitWheresatGraph(repo)
    identifier = graph.cumulative_patch_identifier(before, after)

    assert identifier is not None, (
        "the two revisions differ, so the range carries a patch to identify"
    )


def test_a_staging_failure_is_a_graph_fault(tmp_path: Path) -> None:
    """Temporary storage that cannot take the patch is a graph fault.

    The patch is staged before ``git patch-id`` reads it, and a failure there
    is not an answer about the repository. Raising the port's own failure keeps
    it inside the deep scan's handler, which keeps the tree matches that were
    already read and reports the change pass as incomplete; an ``OSError``
    would escape the handler and abort the whole command.
    """
    repo, before, after = _converted_repo(tmp_path)
    graph = wheresat_graph.GitWheresatGraph(repo)

    def _full_disk(*_args: object, **_kwargs: object) -> typ.NoReturn:
        """Raise the OSError a full disk reports when the patch is staged."""
        msg = "No space left on device"
        raise OSError(msg)

    with (
        mock.patch.object(wheresat_diffs.tempfile, "TemporaryFile", _full_disk),
        pytest.raises(WheresatGraphError),
    ):
        graph.cumulative_patch_identifier(before, after)


def test_changed_paths_and_patch_id_include_a_gitlink_despite_config(
    tmp_path: Path,
) -> None:
    """A configured submodule ignore cannot hide a gitlink change.

    Both diff reads must override ``diff.ignoreSubmodules=all``: otherwise a
    submodule pointer change disappears from the raw path comparison and from
    the cumulative patch, letting a prefix that changed only a gitlink look
    unchanged.
    """
    repo, before, after = _gitlink_repo(tmp_path)
    graph = wheresat_graph.GitWheresatGraph(repo)

    changes = graph.changed_paths(before, after)

    assert "vendor/lib" in changes, (
        f"the gitlink change must be reported despite the config, got {changes}"
    )
    assert changes["vendor/lib"].before is not None, "the old gitlink has a state"
    assert changes["vendor/lib"].after is not None, "the new gitlink has a state"
    assert graph.cumulative_patch_identifier(before, after) is not None, (
        "the cumulative patch must not look empty when only a gitlink changed"
    )


def test_a_non_utf8_text_diff_still_gets_a_patch_identifier(
    tmp_path: Path,
) -> None:
    """Bytes GitPython decodes as surrogates can be staged for ``patch-id``.

    GitPython decodes diff output with ``surrogateescape``; encoding it with
    strict UTF-8 raises on a lone surrogate for a byte such as ``0xe9``. The
    same codec and error handler must be used when staging the patch. An ASCII
    control proves the path works without non-UTF-8 bytes as well.
    """
    repo, before, after = _non_utf8_repo(tmp_path)
    graph = wheresat_graph.GitWheresatGraph(repo)

    identifier = graph.cumulative_patch_identifier(before, after)
    assert identifier is not None, (
        "a text diff carrying byte 0xe9 must still be identifiable"
    )

    ascii_repo, ascii_before, ascii_after = _ascii_repo(tmp_path)
    ascii_graph = wheresat_graph.GitWheresatGraph(ascii_repo)
    assert (
        ascii_graph.cumulative_patch_identifier(ascii_before, ascii_after) is not None
    ), "the ASCII control must also be identifiable"


def test_a_history_read_does_not_reuse_a_stale_shallowness_answer(
    tmp_path: Path,
) -> None:
    """A repository another process makes shallow cannot be read as whole.

    The port remembers whether the repository is shallow because several reads
    ask, and nothing here writes. That reasoning does not cover another process:
    a graft written after the first answer turns every listing into one that
    stops at the graft, and a remembered ``False`` would let this read report a
    truncated history as the whole of it — a boundary cut from a partial
    history.
    """
    repo = git_repo_helpers.seed_repo(tmp_path / "repo")
    git_repo_helpers.advance(repo, message="One")
    git_repo_helpers.advance(repo, message="Two")
    graph = wheresat_graph.GitWheresatGraph(repo)

    whole = graph.history("HEAD")
    assert len(whole) > 1, "the repository is full, so the first read is complete"

    _graft(repo, "HEAD")

    with pytest.raises(ShallowHistoryError):
        graph.history("HEAD")


def test_a_merge_in_the_range_is_named_by_the_read(tmp_path: Path) -> None:
    """The range's merges are what a replay cannot reproduce, so they are read.

    ``git rebase`` drops a merge commit under its default settings, so a range
    holding one cannot be replayed by the ``git rebase --onto`` the report
    prints: the resolution the merge carried exists on neither parent and would
    be lost. The port names the merges in a range so the report can say so.
    """
    repo = git_repo_helpers.seed_repo(tmp_path / "repo")
    base = repo.head.commit.hexsha
    repo.git.checkout("-b", "side")
    side = git_repo_helpers.commit_file(
        repo, tmp_path / "repo" / "side.txt", "side work", "Side work"
    )
    repo.git.checkout("main")
    git_repo_helpers.commit_file(
        repo, tmp_path / "repo" / "main.txt", "main work", "Main work"
    )
    repo.git.merge("--no-ff", "-m", "Merge side", side)
    merge = repo.head.commit.hexsha
    git_repo_helpers.commit_file(
        repo, tmp_path / "repo" / "after.txt", "after", "After the merge"
    )
    tip = repo.head.commit.hexsha

    graph = wheresat_graph.GitWheresatGraph(repo)

    assert graph.merge_commits_in_range(base, tip) == (merge,), (
        "the merge is the one commit above the base with more than one parent"
    )
    assert not graph.merge_commits_in_range(base, base), "an empty range names no merge"


def _gitlink_repo(tmp_path: Path) -> tuple[Repo, str, str]:
    """Build a repository whose only change is a gitlink target."""
    repo_path = tmp_path / "repo"
    repo = git_repo_helpers.seed_repo(repo_path)
    first = repo.head.commit.hexsha
    repo.git.update_index("--add", "--cacheinfo", f"160000,{first},vendor/lib")
    repo.git.commit("--no-gpg-sign", "--no-verify", "-m", "Add gitlink")
    before = repo.head.commit.hexsha
    second = git_repo_helpers.advance(repo, message="Second commit")
    repo.git.update_index("--cacheinfo", f"160000,{second},vendor/lib")
    repo.git.commit("--no-gpg-sign", "--no-verify", "-m", "Move gitlink")
    after = repo.head.commit.hexsha
    repo.git.config("diff.ignoreSubmodules", "all")
    return repo, before, after


def _non_utf8_repo(tmp_path: Path) -> tuple[Repo, str, str]:
    """Build a repository with a non-UTF-8 text change."""
    repo_path = tmp_path / "repo"
    repo = git_repo_helpers.seed_repo(repo_path)
    path = repo_path / "legacy.txt"
    path.write_bytes(b"caf\xe9\n")
    repo.git.add(path.as_posix())
    repo.git.commit("--no-gpg-sign", "--no-verify", "-m", "Non UTF-8 text")
    before = repo.head.commit.hexsha
    path.write_bytes(b"caf\xe9 changed\n")
    repo.git.add(path.as_posix())
    repo.git.commit("--no-gpg-sign", "--no-verify", "-m", "Change non UTF-8 text")
    return repo, before, repo.head.commit.hexsha


def _ascii_repo(tmp_path: Path) -> tuple[Repo, str, str]:
    """Build the ASCII control repository and return it with both commits."""
    repo_path = tmp_path / "ascii"
    repo = git_repo_helpers.seed_repo(repo_path)
    before = repo.head.commit.hexsha
    after = git_repo_helpers.commit_file(
        repo, repo_path / "plain.txt", "changed\n", "Plain ASCII change"
    )
    return repo, before, after


def _graft(repo: Repo, rev: str) -> None:
    """Write a shallow boundary at ``rev``, as another process would.

    The graft file is Git's own record of where a shallow clone stops, and
    writing it is exactly what a depth-limited fetch does to a repository it
    has finished with.
    """
    head = repo.git.rev_parse(rev)
    shallow = Path(repo.git_dir) / "shallow"
    shallow.write_text(f"{head}\n")
    assert repo.git.rev_parse("--is-shallow-repository").strip() == "true", (
        "the graft should have made the repository shallow, so the case "
        "exercises the cache rather than a Git default"
    )


def _changed_tree(tmp_path: Path) -> tuple[Repo, str, str]:
    """Commit one tree, change every kind of path, and return the two commits."""
    repo_path = tmp_path / "repo"
    repo = git_repo_helpers.seed_repo(repo_path)
    (repo_path / "keep.txt").write_text("one\n", encoding="utf-8")
    (repo_path / "mode.sh").write_text("script\n", encoding="utf-8")
    (repo_path / "gone.txt").write_text("gone\n", encoding="utf-8")
    (repo_path / "old-link").symlink_to("keep.txt")
    repo.git.add("-A")
    repo.git.commit("--no-gpg-sign", "--no-verify", "-m", "Files")
    before = repo.head.commit.hexsha
    (repo_path / "keep.txt").write_text("two\n", encoding="utf-8")
    (repo_path / "mode.sh").chmod(0o755)
    (repo_path / "gone.txt").unlink()
    (repo_path / "old-link").unlink()
    (repo_path / "old-link").symlink_to("mode.sh")
    (repo_path / "new file.txt").write_text("new\n", encoding="utf-8")
    repo.git.add("-A")
    repo.git.commit("--no-gpg-sign", "--no-verify", "-m", "Changes")
    return repo, before, repo.head.commit.hexsha


def test_changed_paths_reports_each_path_state_across_kinds_of_change(
    tmp_path: Path,
) -> None:
    """Raw diff reads report add, modify, delete, mode and path whitespace.

    Each raw header carries both sides' mode and blob, so a change can be
    compared with another diff path by path: an added path has no before
    state, a deleted one no after state, a mode change keeps the blob, and a
    path containing a space is read unquoted.
    """
    repo, before, after = _changed_tree(tmp_path)
    changes = wheresat_graph.GitWheresatGraph(repo).changed_paths(before, after)

    assert set(changes) == {
        "keep.txt",
        "mode.sh",
        "gone.txt",
        "old-link",
        "new file.txt",
    }, "every changed path, including one with a space, is reported"
    added = changes["new file.txt"]
    assert added.before is None, "an added path has no before state"
    assert added.after is not None, "an added path has an after state"
    assert added.after[0] == "100644", "a regular file is added with mode 100644"
    deleted = changes["gone.txt"]
    assert deleted.after is None, "a deleted path has no after state"
    assert deleted.before is not None, "a deleted path has a before state"
    assert deleted.before[0] == "100644", "the deleted file had mode 100644"
    mode_change = changes["mode.sh"]
    assert mode_change.before is not None, "a mode change has a before state"
    assert mode_change.after is not None, "a mode change has an after state"
    assert mode_change.before[0] == "100644", "the file started as regular"
    assert mode_change.after[0] == "100755", "the file became executable"
    assert mode_change.before[1] == mode_change.after[1], "a mode change keeps the blob"
    keep = changes["keep.txt"]
    assert keep.before is not None, "a content change has a before state"
    assert keep.after is not None, "a content change has an after state"
    assert keep.before[1] != keep.after[1], "a content change changes the blob"
    link = changes["old-link"]
    assert link.before is not None, "a symlink change has a before state"
    assert link.after is not None, "a symlink change has an after state"
    assert link.before[0] == "120000", "the old symlink has mode 120000"
    assert link.after[0] == "120000", "the new symlink has mode 120000"
    assert link.before[1] != link.after[1], "the symlink target changed"


def test_changed_paths_is_empty_for_identical_trees(tmp_path: Path) -> None:
    """A diff between a commit and itself changes no path."""
    repo = git_repo_helpers.seed_repo(tmp_path / "repo")
    head = repo.head.commit.hexsha
    graph = wheresat_graph.GitWheresatGraph(repo)

    assert not graph.changed_paths(head, head), (
        "a commit compared with itself changes no path"
    )


def test_changed_paths_refuses_a_malformed_raw_diff() -> None:
    """A raw diff this port cannot parse is a fault, not an empty change set.

    A silently dropped path would read as a path the landing never touched, so
    an unreadable header raises rather than returning a partial mapping.
    """
    with pytest.raises(WheresatGraphError):
        wheresat_diffs._raw_changes(":malformed\0path.txt\0", where="a..b")
    with pytest.raises(WheresatGraphError):
        wheresat_diffs._raw_changes(":100644\0path.txt\0", where="a..b")


def test_changed_paths_refuses_a_failed_diff(tmp_path: Path) -> None:
    """A diff Git refuses is a graph fault rather than an empty answer."""
    repo = git_repo_helpers.seed_repo(tmp_path / "repo")
    head = repo.head.commit.hexsha
    graph = wheresat_graph.GitWheresatGraph(repo)

    with pytest.raises(WheresatGraphError):
        graph.changed_paths(head, "no-such-revision")
