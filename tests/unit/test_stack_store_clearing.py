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
read gives in ``test_stack_store_reads.py``, and what each of these operations
leaves behind when Git refuses it in ``test_stack_store_refusals.py``.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from git import Git

from git_donkey import (
    stack_record_git,
    stack_record_ports,
    stack_records,
    stack_store,
    stack_writes,
)
from tests.git_repo_helpers import config_section
from tests.unit.stack_store_helpers import (
    CHILD,
    EXPIRE,
    NEIGHBOUR,
    advance,
    anchor,
    backdate_tombstone,
    backdate_tombstone_ref,
    branch_names_in,
    commit_on,
    delete_branch,
    delete_ref_surgically,
    make_record,
    make_repo,
    make_writer,
    namespace_violations,
    tombstone_log,
)


def test_sweep_converts_an_orphan_into_a_tombstone(tmp_path: Path) -> None:
    """The recorded tip is the strongest statement that outlives the branch."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))
    moved = advance(repo)
    store.refresh(make_record(CHILD, base, tip=moved), expected_old=base)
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


def test_sweep_leaves_a_record_whose_branch_was_recreated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    monkeypatch: pytest.MonkeyPatch,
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
        """Classify the tombstone, then replace it with a fresher tip."""
        generations = classify(reader, expire)
        store.preserve_tip(CHILD, other)
        return generations

    monkeypatch.setattr(
        stack_store.GitStackRecordReader,
        "_expired_generations",
        classify_then_rewrite,
    )

    assert not store.prune(EXPIRE), (
        "the tombstone that passed the age check is no longer there to prune"
    )

    assert store.tombstone(CHILD) == other, (
        "the tombstone written after classification, and the tip it alone "
        "preserves, survive the prune"
    )


def test_sweep_keeps_the_record_when_no_tombstone_stands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused tombstone write leaves the record, because it is the only tip.

    ``_sweep_one`` writes the tombstone create-only and suppresses the
    refusal, because one legitimate refusal exists: a competing tombstone that
    appeared after classification is the stronger evidence and is kept. Any
    other refusal — a held ref lock, a bad object — means no tombstone stands,
    and a sweep that went on to clear the record would destroy the tip's only
    recorded reference while reporting a tombstone it never wrote.
    """
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))
    delete_ref_surgically(repo, CHILD)

    def refuse(
        _writer: stack_writes.GitStackRecordWriter,
        branch: str,
        _tip: str,
        *,
        expected_old: str | None,
    ) -> None:
        """Refuse the create-only write for a reason that writes no tombstone."""
        msg = f"cannot write the tombstone for {branch!r}: the ref is locked"
        raise stack_record_ports.StackRecordError(msg)

    monkeypatch.setattr(stack_writes.GitStackRecordWriter, "_preserve_tip", refuse)

    with pytest.raises(
        stack_record_ports.StackRecordError, match="record that names its tip is left"
    ):
        store.sweep(store.orphans())

    assert store.tombstone(CHILD) is None, "no tombstone was written"
    assert anchor(repo, CHILD) == base, (
        "the record survives with the tip it alone still names"
    )
    assert config_section(repo, CHILD), "and so do the values that carry the tip"


def test_sweep_keeps_the_record_when_git_refuses_the_tombstone_ref(
    tmp_path: Path,
) -> None:
    """A tombstone ref another writer holds is a fault, not a competing tombstone.

    The create-only write is refused for a reason that leaves no tombstone
    standing: a lock file beside the ref, which is a writer mid-update. The
    record is the tip's only remaining reference, so the sweep reports the
    refusal and leaves it rather than clearing a record whose tip would then
    survive nowhere. The lock is planted because nothing short of another
    process can put Git in that state.
    """
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))
    delete_ref_surgically(repo, CHILD)
    ref = stack_record_git.tombstone_ref_path(CHILD)
    lock = Path(repo.common_dir) / f"{ref}.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("")

    with pytest.raises(
        stack_record_ports.StackRecordError, match="record that names its tip is left"
    ):
        store.sweep(store.orphans())

    assert store.tombstone(CHILD) is None, "no tombstone stands"
    assert anchor(repo, CHILD) == base, "and the record that names the tip survives"
    assert config_section(repo, CHILD), "with the values that carry the tip"


def test_sweep_clears_the_record_when_a_competing_tombstone_stands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A tombstone that appeared after classification is kept, not replaced.

    The create-only write is refused because the tombstone already holds a tip
    observed later than the one this sweep read. That is the refusal the
    suppression exists for: the tombstone is the stronger evidence, so the
    record is cleared and the newer tip survives. The competing write is made
    from inside the create-only attempt, which is the only way to put it
    between the sweep's classification and its write.
    """
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))
    later = commit_on(repo, CHILD)
    delete_ref_surgically(repo, CHILD)
    real = stack_writes.GitStackRecordWriter._preserve_tip

    def race(
        writer: stack_writes.GitStackRecordWriter,
        branch: str,
        tip: str,
        *,
        expected_old: str | None,
    ) -> None:
        """Write the competitor first, then make the real create-only attempt."""
        if not expected_old:
            # The create-only write is the one the sweep makes after
            # classification, and `""` states "no tombstone must exist".
            real(writer, branch, later, expected_old=None)
        real(writer, branch, tip, expected_old=expected_old)

    monkeypatch.setattr(stack_writes.GitStackRecordWriter, "_preserve_tip", race)

    assert store.sweep(store.orphans()) == (CHILD,), "the orphan is cleared"

    assert store.tombstone(CHILD) == later, (
        "the tombstone observed later than the sweep's read is kept"
    )
    assert anchor(repo, CHILD) is None, "and the live record it replaces is gone"


def test_sweep_clears_an_orphan_whose_recorded_tip_was_collected(
    tmp_path: Path,
) -> None:
    """An anchor keeps the boundary alive, not the tip the record recorded.

    A record whose branch was deleted can name a tip Git has since collected.
    Preserving that tip cannot succeed, so a sweep that stopped there would fail
    on the same record on every run. The tip is checked first: when the object
    is confirmed missing the orphan is cleared without inventing a tombstone,
    and the sweep moves on.
    """
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))
    collected = "1111111111111111111111111111111111111111"
    repo.git.config("--local", f"branch.{CHILD}.stackBaseRecordedFrom", collected)
    delete_ref_surgically(repo, CHILD)

    assert not store.sweep(store.orphans()), (
        "an orphan whose tip was collected has no tip to preserve"
    )

    assert store.tombstone(CHILD) is None, "and no tombstone is invented for it"
    assert anchor(repo, CHILD) is None, "the anchor is cleared all the same"
    assert namespace_violations(repo) == set(), "so INV-9 holds again"


def test_sweep_keeps_the_record_when_the_recorded_tip_is_corrupt(
    tmp_path: Path,
) -> None:
    """A corrupt object is not a confirmed absence and must not be cleared.

    Git exits 128 for an unreadable loose object, the same status it uses for
    other failures, so the sweep checks specifically for the quiet ``rev-parse``
    absence answer instead of treating every 128 as missing.
    """
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))
    corrupt = "a" * 40
    object_path = Path(repo.git_dir) / "objects" / corrupt[:2] / corrupt[2:]
    object_path.parent.mkdir(parents=True, exist_ok=True)
    object_path.write_bytes(b"not a valid zlib stream")
    repo.git.config("--local", f"branch.{CHILD}.stackBaseRecordedFrom", corrupt)
    delete_ref_surgically(repo, CHILD)

    with pytest.raises(stack_record_ports.StackRecordError, match="cannot read"):
        store.sweep(store.orphans())

    assert anchor(repo, CHILD) == base, "the record and anchor are left in place"
    assert store.tombstone(CHILD) is None, "no tombstone is invented"


def test_sweep_keeps_the_record_when_the_recorded_tip_is_not_a_commit(
    tmp_path: Path,
) -> None:
    """A readable object that is not a commit is a fault, not an absence."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    store = make_writer(repo)
    store.create(make_record(CHILD, base))
    tree = repo.head.commit.tree.hexsha
    repo.git.config("--local", f"branch.{CHILD}.stackBaseRecordedFrom", tree)
    delete_ref_surgically(repo, CHILD)

    with pytest.raises(stack_record_ports.StackRecordError, match="cannot read"):
        store.sweep(store.orphans())

    assert anchor(repo, CHILD) == base, "the record is not cleared"
    assert store.tombstone(CHILD) is None, "and no tombstone is written"


def test_prune_refuses_an_empty_expiry(tmp_path: Path) -> None:
    """An empty expression is a usage error, not a licence to delete everything."""
    repo = make_repo(tmp_path)

    with pytest.raises(ValueError, match="must not be empty"):
        make_writer(repo).prune("   ")


def test_one_listing_answers_every_orphan_an_operation_is_asked_about(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rescuable report and a sweep each ask for the configuration once.

    The listing is the repository's whole configuration, so reading it per
    orphan costs a Git process for every record the repository holds, and a
    sweep pays it twice over: once for the report of what it would preserve and
    once for the write. Each operation lists it once, however many orphans it
    is handed. The counts below are of the calls Git was actually asked to
    make.
    """
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    store = make_writer(repo)
    for branch in (CHILD, NEIGHBOUR):
        repo.git.branch(branch, base)
        store.create(make_record(branch, base))
        delete_ref_surgically(repo, branch)
    orphans = store.orphans()
    assert orphans == (CHILD, NEIGHBOUR), "both records are orphans"
    listings: list[tuple[object, ...]] = []
    real_config = repo.git.config

    def counting_config(_git: Git, *args: object, **kwargs: object) -> str:
        """Answer every configuration call, counting the full listings."""
        if "--list" in args:
            listings.append(args)
        return real_config(*args, **kwargs)

    monkeypatch.setattr(Git, "config", counting_config, raising=False)

    assert store.rescuable(orphans) == (CHILD, NEIGHBOUR), "both tips survive"

    assert len(listings) == 1, (
        "the report lists the configuration once for both orphans rather than "
        "once for each of them"
    )
    listings.clear()

    assert store.sweep(orphans) == (CHILD, NEIGHBOUR), "both tips are preserved"

    assert len(listings) == 1, (
        "the sweep lists it once too, because every orphan is read before the "
        "first record is cleared"
    )


def test_sweep_preserves_the_new_tip_beside_a_retained_generation(
    tmp_path: Path,
) -> None:
    """A generation from an earlier incarnation does not block the new tip."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    old_tip = commit_on(repo, CHILD)
    new_tip = advance(repo)
    repo.git.update_ref(f"refs/heads/{CHILD}", new_tip)
    store = make_writer(repo)
    store.preserve_tip(CHILD, old_tip)
    store.create(make_record(CHILD, new_tip, tip=new_tip))
    delete_ref_surgically(repo, CHILD)

    assert store.sweep(store.orphans()) == (CHILD,), "the orphan is swept"

    generation = stack_record_git.tombstone_generation_ref_path(CHILD, old_tip)
    assert store.tombstone(CHILD) == new_tip, "the new tip becomes the primary"
    assert store.tombstones(CHILD) == (
        (stack_record_git.tombstone_ref_path(CHILD), new_tip),
        (generation, old_tip),
    ), "the retained generation survives beside the new primary"


def test_prune_deletes_an_expired_generation_beside_a_fresh_primary(
    tmp_path: Path,
) -> None:
    """A generation expires on its own age without taking the primary with it."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    old_tip = commit_on(repo, CHILD)
    new_tip = advance(repo)
    store = make_writer(repo)
    store.preserve_tip(CHILD, old_tip)
    store.preserve_tip(CHILD, new_tip)
    generation = stack_record_git.tombstone_generation_ref_path(CHILD, old_tip)
    backdate_tombstone_ref(repo, generation, days=100)

    assert store.expired(EXPIRE) == (CHILD,), "the old generation is past the window"
    assert store.prune(EXPIRE) == (CHILD,), "and pruning removes it"

    assert store.tombstone(CHILD) == new_tip, "the fresh primary is kept"
    assert store.tombstones(CHILD) == (
        (stack_record_git.tombstone_ref_path(CHILD), new_tip),
    ), "the expired generation is gone"


def test_prune_reports_a_branch_once_when_both_tombstones_expire(
    tmp_path: Path,
) -> None:
    """Two expired refs for one name are one branch in the report."""
    repo = make_repo(tmp_path)
    base = repo.head.commit.hexsha
    repo.git.branch(CHILD, base)
    old_tip = commit_on(repo, CHILD)
    new_tip = advance(repo)
    store = make_writer(repo)
    store.preserve_tip(CHILD, old_tip)
    store.preserve_tip(CHILD, new_tip)
    generation = stack_record_git.tombstone_generation_ref_path(CHILD, old_tip)
    backdate_tombstone(repo, CHILD, days=100)
    backdate_tombstone_ref(repo, generation, days=100)

    assert store.expired(EXPIRE) == (CHILD,), "one branch is reported"
    assert store.prune(EXPIRE) == (CHILD,), "and one branch is returned"
    assert not store.tombstones(CHILD), "both expired tombstones are deleted"
