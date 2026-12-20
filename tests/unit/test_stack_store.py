"""Unit tests for the creating, refreshing, and entombing half of the store.

The store's contract is mostly Git's own behaviour, so every test here runs
against a real temporary repository rather than a double for ``Repo``. Whether
a configuration subsection keeps the case and the punctuation of a branch name,
whether a ref update can be made create-only, and whether deleting a branch
destroys its configuration section are all facts about Git; a Python double
would only assert the test author's belief about them. The namespace invariant
(INV-9) is checked the same way, by reading ``refs/stack-bases/`` and
``refs/heads/`` through Git and comparing the two sets, never by asking the
store under test.

The pure format and its reconciliation rules are covered in
``test_stack_records.py``, and the interleavings of these operations in
``tests/integration/test_stack_record_lifecycle.py``. The answers a read gives
are in ``test_stack_store_reads.py``, what Git leaves behind when it refuses a
write in ``test_stack_store_refusals.py``, the sweep and the prune — which
clear what a deleted branch left behind — in ``test_stack_store_clearing.py``,
and the guards around a tombstone write in ``test_stack_store_tombstones.py``.
"""

from __future__ import annotations

import threading
import typing as typ

import pytest

from git_donkey import (
    stack_record_git,
    stack_record_lock,
    stack_record_ports,
    stack_records,
    stack_writes,
    wheresat,
)
from tests.git_repo_helpers import config_section
from tests.unit.stack_store_helpers import (
    CHILD,
    NEIGHBOUR,
    OID_MATCHER,
    RENAMED,
    advance,
    anchor,
    commit_on,
    delete_branch,
    delete_ref_surgically,
    make_record,
    make_repo,
    make_writer,
    namespace_violations,
    rename_branch,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from git import Repo
    from syrupy.assertion import SnapshotAssertion


def test_create_writes_the_anchor_and_the_four_canonical_keys(
    tmp_path: Path, snapshot: SnapshotAssertion
) -> None:
    """The stored record is the five artefacts the design document names."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)

    make_writer(repo).create(make_record(CHILD, base))

    assert anchor(repo, CHILD) == base, "the anchor keeps the boundary reachable"
    assert config_section(repo, CHILD) == snapshot(matcher=OID_MATCHER), (
        "exactly the four canonical lower-case keys are written"
    )
    assert namespace_violations(repo) == set(), "the branch exists, so INV-9 holds"


def test_create_refuses_a_second_record_and_changes_nothing(tmp_path: Path) -> None:
    """Create-only is what stops one writer overwriting another writer's record."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))
    moved = advance(repo)

    with pytest.raises(stack_record_ports.StackRecordConflictError):
        store.create(make_record(CHILD, moved))

    assert anchor(repo, CHILD) == base, "the first writer's anchor survives"
    assert config_section(repo, CHILD)["stackbase"] == base, (
        "the first writer's values survive"
    )


def test_create_refuses_when_only_the_configuration_survives(tmp_path: Path) -> None:
    """A configuration without an anchor is a record, so it is not overwritten."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    repo.git.config("--local", f"branch.{CHILD}.stackBase", base)

    with pytest.raises(stack_record_ports.StackRecordConflictError):
        make_writer(repo).create(make_record(CHILD, base))

    assert anchor(repo, CHILD) is None, "the refused create wrote no anchor"


def test_create_writes_nothing_when_the_record_does_not_round_trip(
    tmp_path: Path,
) -> None:
    """A record this package cannot read back is refused before any write."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)

    with pytest.raises(ValueError, match="round trip"):
        make_writer(repo).create(make_record(CHILD, "abc1234"))

    assert anchor(repo, CHILD) is None, "no anchor was written"
    assert not config_section(repo, CHILD), "no configuration was written"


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


def test_a_preserve_tip_waits_for_the_record_lock(tmp_path: Path) -> None:
    """A concurrent preserve_tip is serialised with a prune's tombstone work.

    A prune classifies tombstones by age and then deletes them; if a writer
    could replace a tombstone in between, the prune's compare-and-swap could
    delete a fresh tombstone that happens to name the same commit. The public
    preserve_tip therefore takes the record lock, and a second preserve_tip
    waits until the lock is released.
    """
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    other = advance(repo)
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    finished = threading.Event()
    errors: list[BaseException] = []

    def other_preserve() -> None:
        """Preserve a tip from a second thread, recording the finish."""
        try:
            store.preserve_tip(CHILD, other)
        except BaseException as exc:  # ruff: ignore[catch-exception-or-base-exception] - surfaced by assertions
            errors.append(exc)
        finally:
            finished.set()

    with stack_record_lock.record_lock(repo):
        thread = threading.Thread(target=other_preserve)
        thread.start()
        assert not finished.wait(timeout=0.5), (
            "a preserve_tip blocks while the record lock is held"
        )

    thread.join(timeout=10)
    assert finished.is_set(), "and completes once the lock is released"
    assert not errors, f"the waiting preserve_tip succeeded, got: {errors}"
    assert store.tombstone(CHILD) == other, "the tombstone names the preserved tip"


def test_clearing_after_a_deletion_leaves_a_recreated_branch_alone(
    tmp_path: Path,
) -> None:
    """A record clear runs only while the branch is still gone.

    ``git plonk`` deletes a branch and then clears whatever record it left
    behind, and the branch it deleted need not have had one: a parent created
    from the trunk has no record, yet its tip is what the deletion preserves.
    In that case another ``git donkey`` run can recreate the branch and write
    its record between the deletion and the clear. An unguarded clear would
    then unset the new record's values and remove its anchor — a record the
    reader reports as malformed, with the new boundary's attestation destroyed.
    The clear re-checks that the branch is gone under the record lock, so the
    recreated branch keeps what it wrote.
    """
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    # The branch plonk deleted had no record of its own, which is the state
    # every ordinary parent is in.
    delete_branch(repo, CHILD, "-D")
    # It is recreated and recorded before the delayed clear reaches it.
    repo.git.branch(CHILD, base)
    recreated = make_record(CHILD, base)
    store.create(recreated)
    before = config_section(repo, CHILD)

    store.clear_orphan_record(CHILD)

    assert anchor(repo, CHILD) == base, "the recreated branch keeps its anchor"
    assert config_section(repo, CHILD) == before, (
        "and the values that carry its boundary are left whole"
    )
    assert store.read(CHILD) == recreated, (
        "so the record reads back as the one the recreated branch wrote"
    )


def test_clearing_after_a_deletion_clears_a_branch_that_is_still_gone(
    tmp_path: Path,
) -> None:
    """The positive control: a branch that really is gone has its record cleared."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))
    delete_branch(repo, CHILD, "-D")

    store.clear_orphan_record(CHILD)

    assert anchor(repo, CHILD) is None, "the anchor the deletion left is cleared"
    assert not config_section(repo, CHILD), "and nothing of the record survives"
    assert not store.orphans(), "so the branch is no longer an orphan"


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


def test_an_entombment_preserves_the_tip_and_clears_the_live_record(
    tmp_path: Path,
) -> None:
    """The tombstone survives the branch it describes; the live record does not."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))

    store.preserve_tip(CHILD, base)
    delete_branch(repo, CHILD, "-D")
    store.clear_record(CHILD)

    assert store.tombstone(CHILD) == base, "the tip is preserved for the children"
    assert store.read(CHILD) == stack_records.RecordAbsent(), (
        "the live record went with the branch"
    )
    assert namespace_violations(repo) == set(), (
        "clearing the record removes the anchor the deletion left behind, so "
        "INV-9 holds after a plonk deletion"
    )


def test_preserving_a_tip_records_it_for_a_branch_with_no_record(
    tmp_path: Path,
) -> None:
    """A parent created from the trunk has no record, yet its tip matters."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)

    make_writer(repo).preserve_tip(CHILD, base)

    assert make_writer(repo).tombstone(CHILD) == base, (
        "the common case is a branch with no record of its own"
    )


def test_creating_a_record_retires_a_tombstone_for_the_same_branch(
    tmp_path: Path,
) -> None:
    """The name is live again, so the old incarnation's tip must not answer."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.preserve_tip(CHILD, base)
    store.clear_record(CHILD)

    store.create(make_record(CHILD, base))

    assert store.tombstone(CHILD) is None, (
        "a live record and a tombstone never describe the same branch"
    )
    assert isinstance(store.read(CHILD), stack_records.StackRecord), (
        "the branch has a live record again"
    )


def test_a_read_after_a_write_is_not_answered_from_before_it(tmp_path: Path) -> None:
    """A write discards the listing, so the record it wrote is what reads back.

    The store reads before it writes — a create lists the configuration to
    refuse a record that is already there — so a listing that outlived the
    write would answer the read that follows with the state the create found
    rather than the one it left.
    """
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    record = make_record(CHILD, base)
    assert isinstance(store.read(CHILD), stack_records.RecordAbsent), (
        "the branch has no record, and reading it lists the configuration"
    )

    store.create(record)

    assert store.read(CHILD) == record, (
        "the record read back is the one the write made rather than the "
        "configuration as it stood before it"
    )


@pytest.mark.parametrize("branch", ["feature/child", "Feature/X", "release-1.2.3"])
def test_a_record_round_trips_whatever_shape_the_branch_name_has(
    tmp_path: Path, branch: str
) -> None:
    """A hierarchical or dotted name survives Git's configuration quoting."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(branch, base)
    store = make_writer(repo)
    record = make_record(branch, base)

    store.create(record)

    assert store.read(branch) == record, "the name round-trips through the store"
    assert not store.orphans(), "the configuration section is matched exactly"
    assert namespace_violations(repo) == set(), "INV-9 holds for the nested name"
    store.preserve_tip(branch, base)
    store.clear_record(branch)
    assert store.tombstone(branch) == base, "the tombstone mirrors the same layout"


@pytest.mark.parametrize(
    ("operation", "expected"),
    [
        ("create-a-second-record", set()),
        ("refresh", set()),
        ("preserve-without-deleting", set()),
        ("delete-through-plonk", set()),
        ("delete-through-git", {CHILD}),
        ("delete-by-ref-surgery", {CHILD}),
        ("rename-through-git", {CHILD}),
        ("sweep-after-git-delete", set()),
        ("sweep-after-ref-surgery", set()),
    ],
)
def test_the_record_namespace_is_a_subset_of_the_branch_namespace(
    tmp_path: Path, operation: str, expected: set[str]
) -> None:
    """INV-9 after each operation, asserted against Git's own two namespaces."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))

    _perform(store, repo, base, operation)

    assert namespace_violations(repo) == expected, (
        "the record namespace is a subset of the branch namespace afterwards"
    )


@pytest.mark.parametrize(
    "build",
    [stack_record_git.base_ref_path, stack_record_git.tombstone_ref_path],
    ids=["anchor", "tombstone"],
)
def test_a_parent_ref_does_not_block_a_nested_branch_ref(
    tmp_path: Path, build: cabc.Callable[[str], str]
) -> None:
    """A hierarchical branch survives its parent's record being present.

    Git refuses a ref that would sit below an existing ref's path, which is
    what ``cannot lock ref '…/release/fix': '…/release' exists`` reports. Both
    names encode to one path component, so writing the parent's ref and then
    the child's leaves both refs in place. Before the encoding, the second
    write failed and the child could not be recorded or entombed at all.
    """
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    other = advance(repo)

    repo.git.update_ref("--create-reflog", build("release"), base)
    repo.git.update_ref("--create-reflog", build("release/fix"), other)

    for branch, expected in (("release", base), ("release/fix", other)):
        assert repo.git.rev_parse("--verify", build(branch)) == expected, (
            f"the ref for {branch!r} was written and still names its commit"
        )


def _perform(
    store: stack_writes.GitStackRecordWriter,
    repo: Repo,
    base: str,
    operation: str,
) -> None:
    """Apply one named lifecycle operation to the repository."""
    match operation:
        case "create-a-second-record":
            repo.git.branch(NEIGHBOUR, base)
            store.create(make_record(NEIGHBOUR, base))
        case "refresh":
            store.refresh(
                make_record(CHILD, base),
                expected_record=make_record(CHILD, base),
                expected_old=base,
            )
        case "preserve-without-deleting":
            store.preserve_tip(CHILD, base)
        case _:
            _perform_destructive(store, repo, base, operation)


def _perform_destructive(
    store: stack_writes.GitStackRecordWriter,
    repo: Repo,
    base: str,
    operation: str,
) -> None:
    """Apply one named operation that removes the child's branch or its ref."""
    match operation:
        case "delete-through-plonk":
            store.preserve_tip(CHILD, base)
            delete_branch(repo, CHILD, "-D")
            store.clear_record(CHILD)
        case "delete-through-git":
            delete_branch(repo, CHILD)
        case "delete-by-ref-surgery":
            delete_ref_surgically(repo, CHILD)
        case "rename-through-git":
            rename_branch(repo, CHILD, RENAMED)
        case "sweep-after-git-delete":
            delete_branch(repo, CHILD)
            store.sweep(store.orphans())
        case "sweep-after-ref-surgery":
            delete_ref_surgically(repo, CHILD)
            store.sweep(store.orphans())
        case _:  # pragma: no cover - the parameter list is closed
            msg = f"unknown operation {operation!r}"
            raise AssertionError(msg)


def test_creating_a_record_retains_an_incompatible_tombstone_as_a_generation(
    tmp_path: Path,
) -> None:
    """A reused name keeps the old incarnation's tip for its surviving child."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    old_tip = commit_on(repo, CHILD)
    new_tip = advance(repo)
    repo.git.update_ref(f"refs/heads/{CHILD}", new_tip)
    store = make_writer(repo)
    store.preserve_tip(CHILD, old_tip)

    store.create(make_record(CHILD, new_tip))

    generation = stack_record_git.tombstone_generation_ref_path(CHILD, old_tip)
    assert store.tombstone(CHILD) is None, (
        "the primary tombstone is retired beside the live record"
    )
    assert store.tombstones(CHILD) == ((generation, old_tip),), (
        "the incompatible old tip is retained under its generation-qualified ref"
    )
    assert repo.git.rev_parse(generation) == old_tip, (
        "Git names the old tip at the retained generation ref"
    )
    assert isinstance(store.read(CHILD), stack_records.StackRecord), (
        "the new incarnation's record is live"
    )


def test_creating_a_record_retires_a_tombstone_the_new_base_reaches(
    tmp_path: Path,
) -> None:
    """An ancestor tombstone adds nothing once the new branch descends from it."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    new_tip = advance(repo)
    repo.git.update_ref(f"refs/heads/{CHILD}", new_tip)
    store = make_writer(repo)
    store.preserve_tip(CHILD, base)

    store.create(make_record(CHILD, new_tip))

    assert store.tombstone(CHILD) is None, "the compatible tombstone is retired"
    assert not store.tombstones(CHILD), (
        "no generation is kept when the new base already reaches the old tip"
    )


def test_preserving_a_divergent_tip_retains_the_previous_tombstone(
    tmp_path: Path,
) -> None:
    """Re-entombing a reused name keeps both incarnations' parent heads."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    old_tip = commit_on(repo, CHILD)
    new_tip = advance(repo)
    store = make_writer(repo)
    store.preserve_tip(CHILD, old_tip)

    store.preserve_tip(CHILD, new_tip)

    generation = stack_record_git.tombstone_generation_ref_path(CHILD, old_tip)
    assert store.tombstone(CHILD) == new_tip, "the primary names the new tip"
    assert store.tombstones(CHILD) == (
        (stack_record_git.tombstone_ref_path(CHILD), new_tip),
        (generation, old_tip),
    ), "the old primary is retained as a generation beside the new primary"
    assert repo.git.rev_parse(generation) == old_tip, (
        "the generation ref points at the old tip"
    )


def test_preserving_a_descendant_tip_replaces_the_previous_tombstone(
    tmp_path: Path,
) -> None:
    """A later tip that reaches the old one subsumes its tombstone."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    old_tip = commit_on(repo, CHILD)
    new_tip = commit_on(repo, CHILD)
    store = make_writer(repo)
    store.preserve_tip(CHILD, old_tip)

    store.preserve_tip(CHILD, new_tip)

    assert store.tombstone(CHILD) == new_tip, "the primary names the later tip"
    assert store.tombstones(CHILD) == (
        (stack_record_git.tombstone_ref_path(CHILD), new_tip),
    ), "no generation is needed when the new tip reaches the old one"


def test_tombstones_lists_the_primary_before_retained_generations(
    tmp_path: Path,
) -> None:
    """The reader's order puts the current tombstone first."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    old_tip = commit_on(repo, CHILD)
    new_tip = advance(repo)
    store = make_writer(repo)
    store.preserve_tip(CHILD, old_tip)

    store.preserve_tip(CHILD, new_tip)

    entries = store.tombstones(CHILD)
    assert entries[0] == (stack_record_git.tombstone_ref_path(CHILD), new_tip), (
        "the primary ref is listed first"
    )
    assert entries[1] == (
        stack_record_git.tombstone_generation_ref_path(CHILD, old_tip),
        old_tip,
    ), "the retained generation follows"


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
