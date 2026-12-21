"""Unit tests for the sweep and the prune, and for the listing they share.

Both operations clear what a deleted branch left behind. A sweep resolves
orphans — records whose branch is gone — and converts each one whose recorded
tip is still readable into a tombstone; a prune retires tombstones past the
repository's retention window. Neither invents a fact: an orphan with no
readable tip is cleared without a tombstone, and a tombstone whose age cannot
be read is kept rather than guessed at.

The listing case is here because it is about these operations rather than
about the records they clear. A report over every orphan, and the sweep that
follows it, each ask Git for the repository's configuration once however many
orphans they are handed, which is only observable when an operation is given
more than one.

The writer's ordinary behaviour is in ``test_stack_store.py``, the answers a
read gives in ``test_stack_store_reads.py``, what each of these operations
leaves behind when Git refuses it in ``test_stack_store_refusals.py``, and the
guards around a tombstone write in ``test_stack_store_tombstones.py``.
"""

from __future__ import annotations

import threading
import time
import typing as typ
from unittest import mock

from git_donkey import stack_record_git, stack_records, stack_store
from tests.git_repo_helpers import config_section
from tests.unit.stack_store_helpers import (
    CHILD,
    EXPIRE,
    NEIGHBOUR,
    advance,
    anchor,
    backdate_tombstone,
    branch_names_in,
    commit_on,
    delete_branch,
    delete_ref_surgically,
    fixed_refresh_clock,
    make_record,
    make_repo,
    make_writer,
    namespace_violations,
    tombstone_log,
)

if typ.TYPE_CHECKING:
    from pathlib import Path


def test_sweep_converts_an_orphan_into_a_tombstone(tmp_path: Path) -> None:
    """The recorded tip is the strongest statement that outlives the branch."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))
    moved = advance(repo)
    store.refresh(
        make_record(CHILD, base, tip=moved),
        expected_record=make_record(CHILD, base),
        expected_old=base,
        completion_clock=fixed_refresh_clock,
    )
    delete_ref_surgically(repo, CHILD)

    assert store.sweep(store.orphans()) == (CHILD,), "the orphan is converted"

    assert store.tombstone(CHILD) == moved, (
        "the tombstone names the recorded tip, not the boundary or the branch"
    )
    assert anchor(repo, CHILD) is None, "the anchor is removed"
    assert not config_section(repo, CHILD), "the configuration is removed"
    assert namespace_violations(repo) == set(), "INV-9 holds again after the sweep"
    assert not store.orphans(), "nothing is left to report"
    assert not store.sweep((CHILD,)), "sweeping a stale name changes nothing"


def test_sweep_finds_a_record_whose_branch_name_holds_a_line_separator(
    tmp_path: Path,
) -> None:
    r"""A ref listing is split only at LF, which is what separates its entries.

    Git permits U+2028 in a ref name, and ``str.splitlines`` also breaks on it,
    so a naive split reads ``old<U+2028>topic`` as ``old`` and discards the
    rest: the orphan's full name never reaches the sweep and its anchor is left
    standing. The listing is split on ``"\n"`` alone, so the whole name is read.
    """
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    branch = "old\u2028topic"
    repo.git.branch(branch, base)
    store = make_writer(repo)
    store.create(make_record(branch, base))
    delete_ref_surgically(repo, branch)

    assert store.orphans() == (branch,), (
        "the whole ref name is read, not the part before U+2028"
    )
    assert store.sweep(store.orphans()) == (branch,), "so the orphan is swept"
    assert store.tombstone(branch) == base, "and its tip is preserved"
    assert namespace_violations(repo) == set(), "INV-9 holds again"


def test_sweep_clears_an_anchor_left_by_a_deletion_through_git(
    tmp_path: Path,
) -> None:
    """`git branch -d` takes the section with it, so only the anchor is left."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))
    delete_branch(repo, CHILD)

    assert store.orphans() == (CHILD,), "the anchor alone is still an orphan"
    assert not store.sweep(store.orphans()), "there is no recorded tip to preserve"

    assert store.tombstone(CHILD) is None, "no tombstone was invented"
    assert anchor(repo, CHILD) is None, "the anchor is removed all the same"
    assert namespace_violations(repo) == set(), "INV-9 holds again"


def test_sweep_keeps_a_tombstone_that_already_exists(tmp_path: Path) -> None:
    """A tombstone already written is kept, not replaced by the boundary read."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))
    tip = commit_on(repo, CHILD)
    repo.git.update_ref(
        "--create-reflog", stack_record_git.tombstone_ref_path(CHILD), tip
    )
    delete_ref_surgically(repo, CHILD)

    assert store.sweep(store.orphans()) == (CHILD,), "the orphan is cleared"

    assert store.tombstone(CHILD) == tip, "the tombstone it already had is kept"
    assert store.tombstone(CHILD) != base, (
        "the recorded boundary does not replace a tip already known"
    )
    assert not config_section(repo, CHILD), "the live record is cleared"


def test_a_tombstone_beside_a_live_branch_survives_a_sweep(tmp_path: Path) -> None:
    """The state a refused deletion leaves is left alone rather than tidied up.

    A caller preserves the tip, asks Git to delete the branch, and clears the
    record only once the deletion has happened, so a deletion Git refuses
    leaves the tombstone and the record together, with the branch itself still
    there. Clearing that record in the sweep would look symmetrical and would
    be wrong: the sweep resolves only records whose branch is gone, because a
    live branch's record is the only attestation of that branch's boundary, and
    clearing it would destroy the attestation while leaving the branch in
    place. The state is benign, and resolves itself when the branch is next
    selected for deletion, so a run reports it as neither an orphan nor
    anything to sweep.
    """
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))
    tip = commit_on(repo, CHILD)

    store.preserve_tip(CHILD, tip)

    assert not store.orphans(), (
        "a branch that still exists is not an orphan, whatever else is written"
    )
    assert not store.sweep(store.orphans()), "so the sweep has nothing to convert"

    assert store.tombstone(CHILD) == tip, "the tombstone the refusal left is kept"
    assert isinstance(store.read(CHILD), stack_records.StackRecord), (
        "the live record still attests the branch's boundary"
    )
    assert anchor(repo, CHILD) == base, "and its anchor still reaches that boundary"
    assert namespace_violations(repo) == set(), (
        "and the branch it belongs to is still there, so INV-9 never broke"
    )
    assert config_section(repo, CHILD), "nor was its record cleared"


def test_sweep_clears_an_unreadable_record_without_inventing_a_tombstone(
    tmp_path: Path,
) -> None:
    """A record that does not parse is cleared, never guessed at."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))
    repo.git.config("--local", f"branch.{CHILD}.stackBase", "abc1234")
    delete_ref_surgically(repo, CHILD)

    assert not store.sweep(store.orphans()), "nothing was converted"

    assert store.tombstone(CHILD) is None, "no tombstone was invented"
    assert anchor(repo, CHILD) is None, "the anchor is removed all the same"
    assert not config_section(repo, CHILD), "and so is the record that did not parse"
    assert namespace_violations(repo) == set(), "INV-9 holds again"


def test_sweep_leaves_a_record_whose_branch_was_recreated(tmp_path: Path) -> None:
    """A branch recreated between classification and mutation is not entombed.

    ``orphans`` can report a name just before another command recreates
    ``refs/heads/<name>``. A sweep that acted on the stale list would write a
    tombstone and clear the record of a branch that is live again, deleting the
    only attestation of its boundary. The head is revalidated at the mutation
    boundary, so the recreated branch keeps its record.
    """
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))
    delete_ref_surgically(repo, CHILD)

    names = store.orphans()
    assert names == (CHILD,), "the branch is gone when the sweep starts"
    # Recreate the branch between the listing and the sweep's mutation.
    repo.git.branch(CHILD, base)

    assert not store.sweep(names), (
        "a branch that exists again is not cleared, whatever the list said"
    )
    outcome = store.sweep_outcome(names)
    assert outcome.skipped == (CHILD,), (
        "the skipped branch is reported apart from rescued and cleared names"
    )
    assert not outcome.rescued, "a skipped branch is not reported as rescued"
    assert not outcome.cleared, "a skipped branch is not reported as cleared"

    assert store.tombstone(CHILD) is None, "no tombstone was written for a live branch"
    assert isinstance(store.read(CHILD), stack_records.StackRecord), (
        "the record that attests the recreated branch's boundary survives"
    )
    assert anchor(repo, CHILD) == base, "and its anchor still reaches that boundary"
    assert namespace_violations(repo) == set(), "INV-9 still holds"


def test_prune_keeps_a_tombstone_inside_the_retention_window(tmp_path: Path) -> None:
    """The default window must not delete a tombstone written seconds ago."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.preserve_tip(CHILD, base)
    store.clear_record(CHILD)

    assert not store.prune(EXPIRE), "a fresh tombstone is inside the ninety day window"
    assert store.tombstone(CHILD) == base, "the tip is still preserved"


def test_prune_deletes_a_tombstone_older_than_the_window(tmp_path: Path) -> None:
    """The positive control: an old tombstone really is removed."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.preserve_tip(CHILD, base)
    store.clear_record(CHILD)
    backdate_tombstone(repo, CHILD, days=100)

    assert store.prune(EXPIRE) == (CHILD,), "a tombstone past the window is pruned"

    assert store.tombstone(CHILD) is None, "the ref no longer resolves"
    assert branch_names_in(repo, stack_record_git.TOMBSTONE_NAMESPACE) == set(), (
        "Git itself no longer lists the tombstone"
    )


def test_prune_deletes_only_the_tombstones_past_the_cutoff(tmp_path: Path) -> None:
    """Retention is per tombstone, so one old parent does not cost a fresh one."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    repo.git.branch(NEIGHBOUR, base)
    store = make_writer(repo)
    store.preserve_tip(CHILD, base)
    store.clear_record(CHILD)
    store.preserve_tip(NEIGHBOUR, base)
    store.clear_record(NEIGHBOUR)
    backdate_tombstone(repo, NEIGHBOUR, days=100)

    assert store.prune(EXPIRE) == (NEIGHBOUR,), (
        "only the backdated tombstone is past the window"
    )

    assert store.tombstone(CHILD) == base, "the fresh tombstone survives"
    assert store.tombstone(NEIGHBOUR) is None, "the old tombstone is gone"


def test_prune_keeps_a_tombstone_whose_age_cannot_be_read(tmp_path: Path) -> None:
    """An unreadable timestamp shortens nothing; the ref is kept instead."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.preserve_tip(CHILD, base)
    store.clear_record(CHILD)
    tombstone_log(repo, CHILD).unlink()
    future = str(int(time.time()) + 60)

    assert not store.prune(future), "a tombstone with no reflog cannot be aged"

    assert store.tombstone(CHILD) == base, "so it is retained rather than guessed at"


def test_prune_deletes_a_tombstone_written_before_an_explicit_instant(
    tmp_path: Path,
) -> None:
    """The comparison runs one way only, stated as an instant rather than a phrase."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.preserve_tip(CHILD, base)
    store.clear_record(CHILD)
    future = str(int(time.time()) + 60)

    assert store.prune(future) == (CHILD,), (
        "a tombstone written before the cutoff is pruned"
    )


def test_prune_keeps_a_tombstone_rewritten_after_the_age_check(
    tmp_path: Path,
) -> None:
    """A tombstone replaced after it was classified is not the one pruned.

    ``prune`` classifies each tombstone by its age and then deletes it. Another
    operation can replace that tombstone with a fresher tip in between, and the
    tip a tombstone names is its only record, so deleting by name would lose it.
    The deletion is bound to the generation that was classified, so a tombstone
    rewritten after the check survives while an unchanged old one is pruned.
    """
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    other = advance(repo)
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.preserve_tip(CHILD, base)
    store.clear_record(CHILD)
    backdate_tombstone(repo, CHILD, days=100)
    aged = store.expired(EXPIRE)
    assert aged == (CHILD,), "the tombstone is past the window when classified"
    # A later operation replaces the same tombstone with a fresher tip between
    # the classification and the delete, which is the race the sweep has to
    # tolerate. The rewrite is staged from the classification itself, so the
    # aged generation is known before the tombstone moves.
    classify = stack_store.GitStackRecordReader._expired_generations

    def classify_then_rewrite(
        reader: stack_store.GitStackRecordReader, expire: str
    ) -> tuple[tuple[str, str, str], ...]:
        """Classify the tombstone, then replace it with a fresher tip.

        The write is made through the inner helper because the public
        ``preserve_tip`` now waits for the record lock the prune holds; the
        hook stages the ref move the prune's compare-and-swap must tolerate.

        Returns
        -------
        tuple[tuple[str, str, str], ...]
            The classification recorded before the tombstone moved.

        """
        generations = classify(reader, expire)
        store._preserve_tip(CHILD, other, expected_old=None)
        return generations

    with mock.patch.object(
        stack_store.GitStackRecordReader,
        "_expired_generations",
        classify_then_rewrite,
    ):
        assert not store.prune(EXPIRE), (
            "the tombstone that passed the age check is no longer there to prune"
        )

    assert store.tombstone(CHILD) == other, (
        "the tombstone written after classification, and the tip it alone "
        "preserves, survive the prune"
    )


def test_prune_skips_a_tombstone_deleted_after_the_age_check(
    tmp_path: Path,
) -> None:
    """A tombstone another writer deletes after classification is skipped."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.preserve_tip(CHILD, base)
    store.clear_record(CHILD)
    backdate_tombstone(repo, CHILD, days=100)
    ref = stack_record_git.tombstone_ref_path(CHILD)
    classify = stack_store.GitStackRecordReader._expired_generations

    def classify_then_delete(
        reader: stack_store.GitStackRecordReader, expire: str
    ) -> tuple[tuple[str, str, str], ...]:
        """Classify the tombstone, then delete it while the prune holds the lock."""
        generations = classify(reader, expire)
        repo.git.update_ref("-d", ref, base)
        return generations

    with mock.patch.object(
        stack_store.GitStackRecordReader,
        "_expired_generations",
        classify_then_delete,
    ):
        assert not store.prune(EXPIRE), (
            "a tombstone deleted after classification is skipped rather than "
            "failing the prune"
        )

    assert store.tombstone(CHILD) is None, "the deleted tombstone is absent"


def test_a_prune_keeps_a_repeated_tip_rewritten_during_the_prune(
    tmp_path: Path,
) -> None:
    """A concurrent A -> B -> A rewrite must not let a prune delete fresh A.

    The repeated tip names the same commit the prune classified, so a
    compare-and-swap on the tip alone cannot tell the old tombstone from the
    fresh one. Holding the record lock across the prune and every preserve_tip
    serialises them: the writer waits, the prune deletes the expired tombstone,
    and the waiting writer then leaves a fresh A that survives.
    """
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    other = advance(repo)
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.preserve_tip(CHILD, base)
    store.clear_record(CHILD)
    backdate_tombstone(repo, CHILD, days=100)
    rewritten = threading.Event()
    errors: list[BaseException] = []
    threads: list[threading.Thread] = []
    completed_during_classification: list[bool] = []

    def rewrite_repeated_tip() -> None:
        """Replace A with B and then A again, recording any failure and finish."""
        try:
            store.preserve_tip(CHILD, other)
            store.preserve_tip(CHILD, base)
        except BaseException as exc:  # ruff: ignore[catch-exception-or-base-exception] - surfaced by assertions
            errors.append(exc)
        finally:
            rewritten.set()

    classify = stack_store.GitStackRecordReader._expired_generations

    def classify_then_rewrite(
        reader: stack_store.GitStackRecordReader, expire: str
    ) -> tuple[tuple[str, str, str], ...]:
        """Classify the aged tombstone, then race a repeated tip against it."""
        generations = classify(reader, expire)
        thread = threading.Thread(target=rewrite_repeated_tip)
        threads.append(thread)
        thread.start()
        completed_during_classification.append(rewritten.wait(timeout=0.5))
        return generations

    with mock.patch.object(
        stack_store.GitStackRecordReader,
        "_expired_generations",
        classify_then_rewrite,
    ):
        assert store.prune(EXPIRE) == (CHILD,), "the expired tombstone is pruned"

    for thread in threads:
        thread.join(timeout=10)
    assert completed_during_classification == [False], (
        "preserve_tip must wait for the record lock the prune holds, rather "
        "than rewriting the tombstone before the prune deletes it"
    )
    assert rewritten.is_set(), "the waiting writer finishes after the prune"
    assert not errors, f"the waiting writer succeeded, got: {errors}"
    assert store.tombstone(CHILD) == base, (
        "the repeated tip written after the prune is fresh and survives"
    )
    assert not store.expired(EXPIRE), "and its new reflog is inside the window"
