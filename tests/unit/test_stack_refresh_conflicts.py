"""Interleaved record updates at the command and store boundaries."""

from __future__ import annotations

import threading
import typing as typ

import pytest

from git_donkey import stack_record_lock, stack_record_ports, wheresat
from tests.git_repo_helpers import config_section
from tests.unit.stack_store_helpers import (
    CHILD,
    advance,
    anchor,
    make_record,
    make_repo,
    make_writer,
)

if typ.TYPE_CHECKING:
    from pathlib import Path


def test_stale_refresh_preserves_a_new_tip_at_the_same_boundary(tmp_path: Path) -> None:
    """Two readers agree on the anchor, but only the first refresh may win."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    observed = make_record(CHILD, base)
    store.create(observed)
    winner = make_record(CHILD, base, tip=advance(repo))
    store.refresh(winner, expected_old=base, expected_record=observed)

    with pytest.raises(stack_record_ports.StackRecordConflictError):
        make_writer(repo).refresh(observed, expected_old=base, expected_record=observed)

    assert store.read(CHILD) == winner, "the newer tip must survive"
    assert anchor(repo, CHILD) == base, "the anchor must stay put"


def test_assessment_cannot_adopt_a_newer_record_mid_run(tmp_path: Path) -> None:
    """A second read must not silently replace the first observation."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    observed = make_record(CHILD, base)
    store.create(observed)
    reader = wheresat._RefreshReader(repo)
    assert reader.read(CHILD) == observed, "the assessment begins at the old tip"
    winner = make_record(CHILD, base, tip=advance(repo))
    store.refresh(winner, expected_old=base, expected_record=observed)

    with pytest.raises(stack_record_ports.StackRecordConflictError):
        reader.read(CHILD)


def test_refresh_requires_the_value_the_caller_expected(tmp_path: Path) -> None:
    """A stale expectation writes nothing, so a lost race is never silent.

    A refresh is the write a run makes after reading a record, and the read it
    made may already have been overtaken. Git's own compare-and-swap decides,
    so a caller that lost the race finds the record as the winner left it
    rather than overwriting it.
    """
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))
    moved = advance(repo)

    with pytest.raises(stack_record_ports.StackRecordConflictError):
        store.refresh(
            make_record(CHILD, moved),
            expected_record=make_record(CHILD, base),
            expected_old=moved,
        )

    assert anchor(repo, CHILD) == base, "the anchor still names the first boundary"
    assert config_section(repo, CHILD)["stackbase"] == base, (
        "the stored values are unchanged"
    )


def test_refresh_with_the_expected_value_updates_both_artefacts(
    tmp_path: Path,
) -> None:
    """The positive control that tells refusing apart from refusing correctly."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))
    moved = advance(repo)
    refreshed = make_record(CHILD, moved, tip=base)

    store.refresh(
        refreshed, expected_record=make_record(CHILD, base), expected_old=base
    )

    assert anchor(repo, CHILD) == moved, "the anchor names the refreshed boundary"
    assert config_section(repo, CHILD)["stackbase"] == moved, (
        "the configuration names the refreshed boundary"
    )
    assert store.read(CHILD) == refreshed, "the refreshed record reads back"


def test_refresh_collapses_identical_repeated_values(tmp_path: Path) -> None:
    """A valid record with repeated values refreshes to one value per key."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))
    repo.git.config("--local", "--add", f"branch.{CHILD}.stackBase", base)
    moved = advance(repo)
    refreshed = make_record(CHILD, moved, tip=base)

    store.refresh(
        refreshed, expected_record=make_record(CHILD, base), expected_old=base
    )

    values = repo.git.config(
        "--local", "--get-all", f"branch.{CHILD}.stackBase"
    ).splitlines()
    assert values == [moved], (
        f"the refresh should leave exactly one stackbase value, got {values!r}"
    )
    assert store.read(CHILD) == refreshed, "the refreshed record reads back"


def test_a_refresh_waits_for_the_record_lock(tmp_path: Path) -> None:
    """A concurrent refresh is serialised, so it cannot interleave its writes.

    The anchor's compare-and-swap protects one Git command, not the record: a
    refresh writes the anchor and then the four values, and a second refresh that
    ran between them could leave the anchor and configuration describing
    different updates. The writer therefore holds one lock across both writes
    and any rollback, and a second writer blocks until it is released.
    """
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))
    moved = advance(repo)
    finished = threading.Event()
    errors: list[BaseException] = []

    def other_refresh() -> None:
        """Refresh from a second thread, recording any failure and the finish."""
        try:
            make_writer(repo).refresh(
                make_record(CHILD, moved),
                expected_record=make_record(CHILD, base),
                expected_old=base,
            )
        except BaseException as exc:  # ruff: ignore[catch-exception-or-base-exception] - surfaced by the assertions
            errors.append(exc)
        finally:
            finished.set()

    with stack_record_lock.record_lock(repo):
        thread = threading.Thread(target=other_refresh)
        thread.start()
        assert not finished.wait(timeout=0.5), (
            "a second refresh blocks while the record lock is held"
        )

    thread.join(timeout=10)
    assert finished.is_set(), "and completes once the lock is released"
    assert not errors, f"the waiting refresh succeeded, got: {errors}"
    assert anchor(repo, CHILD) == moved, "the refresh that ran changed the anchor"
    assert config_section(repo, CHILD)["stackbase"] == moved, (
        "and the configuration it wrote agrees with that anchor"
    )


def test_refresh_with_an_empty_expectation_refuses_an_existing_anchor(
    tmp_path: Path,
) -> None:
    """An empty expectation means "no anchor", which is Git's own reading."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))

    with pytest.raises(stack_record_ports.StackRecordConflictError):
        store.refresh(
            make_record(CHILD, base),
            expected_record=make_record(CHILD, base),
            expected_old="",
        )
