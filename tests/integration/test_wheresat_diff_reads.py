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

import pytest

from git_donkey import wheresat_graph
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


def test_a_staging_failure_is_a_graph_fault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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

    monkeypatch.setattr(wheresat_graph.tempfile, "TemporaryFile", _full_disk)

    with pytest.raises(WheresatGraphError):
        graph.cumulative_patch_identifier(before, after)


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
