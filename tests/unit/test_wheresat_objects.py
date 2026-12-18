"""Unit tests for the raw Git object reads the graph port delegates."""

from __future__ import annotations

import typing as typ

import pytest

from git_donkey import wheresat_objects
from git_donkey.wheresat_errors import WheresatGraphError
from tests import git_repo_helpers

if typ.TYPE_CHECKING:
    from pathlib import Path


def test_commit_parents_reports_the_header_parents_and_root(tmp_path: Path) -> None:
    """A root commit has no parent header; its child reports the parent ID."""
    repo = git_repo_helpers.seed_repo(tmp_path / "repo")
    root = repo.head.commit.hexsha
    child = git_repo_helpers.advance(repo, message="Child")

    assert not wheresat_objects.commit_parents(repo, root), (
        "a root commit records no parent header"
    )
    assert wheresat_objects.commit_parents(repo, child) == (root,), (
        "a child commit records its parent in its own header"
    )


def test_commit_parents_raises_a_graph_fault_for_an_unreadable_commit(
    tmp_path: Path,
) -> None:
    """A missing commit object is a graph fault, not an empty parent list."""
    repo = git_repo_helpers.seed_repo(tmp_path / "repo")

    with pytest.raises(WheresatGraphError, match="cannot read the parents"):
        wheresat_objects.commit_parents(repo, "0" * 40)


def test_tree_of_names_the_commit_tree(tmp_path: Path) -> None:
    """The tree read returns the object ID the commit itself names."""
    repo = git_repo_helpers.seed_repo(tmp_path / "repo")
    commit = repo.head.commit.hexsha

    tree = wheresat_objects.tree_of(repo, commit)

    assert tree == repo.head.commit.tree.hexsha, (
        "the tree read returns the object ID the commit names"
    )
