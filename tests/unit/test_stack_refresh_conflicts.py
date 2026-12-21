"""Protect complete stack-record observations across concurrent refreshes.

These real-Git tests pin the contract in docs/stack-records.md. A stale
expectation must refuse without changing the winning record, even when only
configuration changed and the anchor stayed put. The cases cover admission to
the mutation lock, anchor comparison, successful writes and equality of decoded
configuration with repeated values.

The broader lifecycle lives in test_stack_store.py. Writer-port wiring lives in
test_wheresat_command_writes.py, and tests/integration/test_wheresat_record_writes.py
covers changes during assessment, command refusal output and failed initial
observations.
"""

from __future__ import annotations

import contextlib
import dataclasses
import tempfile
import threading
import typing as typ
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from git_donkey import (
    stack_record_faults,
    stack_record_lock,
    stack_record_ports,
    stack_records,
)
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

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git import Repo


def test_comparison_observes_a_winner_at_lock_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Compare the configuration after admission to the shared mutation lock."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    observed = make_record(CHILD, base)
    store.create(observed)
    winner = dataclasses.replace(observed, evidence=stack_records.EVIDENCE_REFRESHED)
    acquire = stack_record_faults.mutation_lock
    waiting = True

    @contextlib.contextmanager
    def admit_after_winner(repository: Repo) -> cabc.Generator[None]:
        """Complete a competing update just before admitting the stale writer."""
        nonlocal waiting
        if waiting:
            waiting = False
            make_writer(repository).refresh(
                winner,
                expected_old=base,
                expected_record=observed,
                completion_clock=fixed_refresh_clock,
            )
        with acquire(repository):
            yield

    monkeypatch.setattr(stack_record_faults, "mutation_lock", admit_after_winner)

    with pytest.raises(stack_record_ports.StackRecordConflictError):
        store.refresh(
            observed,
            expected_old=base,
            expected_record=observed,
            completion_clock=fixed_refresh_clock,
        )

    assert not waiting, "the competing update ran at lock entry"
    assert store.read(CHILD) == winner, "the winning configuration survives"
    assert anchor(repo, CHILD) == base, "both writers observed the same anchor"


def test_stale_refresh_preserves_a_new_tip_at_the_same_boundary(tmp_path: Path) -> None:
    """Two readers agree on the anchor, but only the first refresh may win."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    observed = make_record(CHILD, base)
    store.create(observed)
    winner = make_record(CHILD, base, tip=advance(repo))
    store.refresh(
        winner,
        expected_old=base,
        expected_record=observed,
        completion_clock=fixed_refresh_clock,
    )

    with pytest.raises(stack_record_ports.StackRecordConflictError):
        make_writer(repo).refresh(
            observed,
            expected_old=base,
            expected_record=observed,
            completion_clock=fixed_refresh_clock,
        )

    assert store.read(CHILD) == winner, "the newer tip must survive"
    assert anchor(repo, CHILD) == base, "the anchor must stay put"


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
            completion_clock=fixed_refresh_clock,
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
        refreshed,
        expected_record=make_record(CHILD, base),
        expected_old=base,
        completion_clock=fixed_refresh_clock,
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
        refreshed,
        expected_record=make_record(CHILD, base),
        expected_old=base,
        completion_clock=fixed_refresh_clock,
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
                completion_clock=fixed_refresh_clock,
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
            completion_clock=fixed_refresh_clock,
        )


@pytest.mark.parametrize(
    "field", ["branch", "parent", "base", "recorded_from", "evidence"]
)
@settings(max_examples=10)
@given(
    suffix=st.text(alphabet="abcdef0123456789", min_size=1, max_size=12),
    repeat=st.booleans(),
    number=st.one_of(st.none(), st.integers(min_value=1, max_value=9999)),
)
def test_complete_record_comparison_rejects_each_changed_field(
    field: str, suffix: str, *, repeat: bool, number: int | None
) -> None:
    """Every decoded field participates in the guarded state transition."""
    with (
        tempfile.TemporaryDirectory() as directory,
        make_repo(Path(directory)) as repo,
    ):
        base = repo.head.commit.hexsha
        if CHILD not in repo.heads:
            repo.git.branch(CHILD, base)
        store = make_writer(repo)
        observed = dataclasses.replace(
            make_record(CHILD, base),
            parent=stack_records.StackParent(
                branch=f"parent-{suffix}" if number is None else None,
                pull_request=stack_records.PullRequestIdentity(
                    "owner/repository", number
                )
                if number is not None
                else None,
            ),
        )
        store.create(observed)
        alternatives = {
            "branch": f"other-{suffix}",
            "parent": stack_records.StackParent(
                branch=f"other-parent-{suffix}", pull_request=None
            ),
            "base": "f" * 40,
            "recorded_from": "e" * 40,
            "evidence": f"other-{suffix}",
        }
        stale = dataclasses.replace(observed, **{field: alternatives[field]})
        if repeat:
            repo.git.config("--local", "--add", f"branch.{CHILD}.stackBase", base)
        before = config_section(repo, CHILD)
        with pytest.raises(stack_record_ports.StackRecordConflictError):
            store.refresh(
                observed,
                expected_old=base,
                expected_record=stale,
                completion_clock=fixed_refresh_clock,
            )
        assert config_section(repo, CHILD) == before, "the current values survive"
        assert anchor(repo, CHILD) == base, "the anchor survives"
        refreshed = dataclasses.replace(
            observed, evidence=stack_records.EVIDENCE_REFRESHED
        )
        store.refresh(
            refreshed,
            expected_old=base,
            expected_record=observed,
            completion_clock=fixed_refresh_clock,
        )
        assert store.read(CHILD) == refreshed, "equal decoded records permit refresh"
