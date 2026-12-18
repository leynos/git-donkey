"""The read-only checkout port reports the branch and remotes resolution needs.

``git wheresat`` resolves a run's names before it reads any evidence. When
``--branch`` names none, the child branch is whichever branch ``HEAD`` has
checked out, and when ``--onto`` names none, the replay target follows the
first configured remote. Both reads belong to the checkout rather than to the
history port, and this suite pins the Git-backed adapter against real
repositories so the domain's resolution sees what Git reports.

Usage
-----
Run this module directly with pytest::

    python -m pytest -k test_wheresat_checkout -q
"""

from __future__ import annotations

import typing as typ

from git_donkey.wheresat_checkout import GitWheresatCheckout
from tests import git_repo_helpers

if typ.TYPE_CHECKING:
    from pathlib import Path


def test_a_checked_out_branch_is_reported_by_name(tmp_path: Path) -> None:
    """The branch a checkout has checked out is its short name."""
    repo = git_repo_helpers.seed_repo(tmp_path / "repo", branch="topic")

    checkout = GitWheresatCheckout(repo)

    assert checkout.checked_out_branch() == "topic", (
        "the checkout port reports the branch HEAD has checked out"
    )


def test_a_detached_head_reports_no_checked_out_branch(tmp_path: Path) -> None:
    """A detached HEAD names no branch, so the port answers ``None``."""
    repo = git_repo_helpers.seed_repo(tmp_path / "repo")
    repo.git.checkout("--detach")

    assert GitWheresatCheckout(repo).checked_out_branch() is None, (
        "a detached checkout has no branch for resolution to default to"
    )


def test_configured_remotes_are_reported_in_configuration_order(
    tmp_path: Path,
) -> None:
    """The first configured remote is the principal one resolution reads."""
    repo = git_repo_helpers.seed_repo(tmp_path / "repo")
    repo.create_remote("zeta", "https://github.com/acme/zeta")
    repo.create_remote("alpha", "https://github.com/acme/alpha")

    assert GitWheresatCheckout(repo).configured_remotes() == ("zeta", "alpha"), (
        "remotes are reported in configuration order, not sorted by name"
    )
