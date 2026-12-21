"""Restore anchor state when a real Git configuration lock blocks publication.

Create and refresh can update an anchor before Git rejects the configuration
write. Rollback must restore that anchor even when it cannot publish its
malformed evidence marker. No configuration edits follow a rejected marker.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from git_donkey import stack_record_ports
from tests.git_repo_helpers import config_section
from tests.unit.stack_store_helpers import (
    CHILD,
    advance,
    anchor,
    fixed_refresh_clock,
    make_record,
    make_repo,
    make_writer,
)


@pytest.mark.parametrize("operation", ["create", "refresh"])
def test_config_lock_does_not_leave_a_failed_write_anchor(
    tmp_path: Path,
    operation: str,
) -> None:
    """An unwritable config leaves both pre-existing configuration and anchor intact."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    writer = make_writer(repo)
    prior = make_record(CHILD, base)
    if operation == "refresh":
        writer.create(prior)
    expected_anchor = anchor(repo, CHILD)
    previous = config_section(repo, CHILD)
    update = make_record(CHILD, advance(repo))
    lock = Path(repo.git_dir) / "config.lock"
    lock.write_text("locked by regression test", encoding="utf-8")
    try:
        if operation == "refresh":
            with pytest.raises(stack_record_ports.StackRecordError):
                writer.refresh(
                    update,
                    base,
                    expected_record=prior,
                    completion_clock=fixed_refresh_clock,
                )
        else:
            with pytest.raises(stack_record_ports.StackRecordError):
                writer.create(update)
    finally:
        lock.unlink()
    assert anchor(repo, CHILD) == expected_anchor, (
        "rollback restores the anchor despite the config lock"
    )
    assert config_section(repo, CHILD) == previous, (
        "a rejected marker changes no configuration"
    )
