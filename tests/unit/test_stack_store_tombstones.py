"""Unit tests for the guards around a tombstone write and its generations.

A sweep converts an orphan's record into a tombstone, but that write is a
compare-and-swap facing other writers: a refusal that leaves no tombstone
standing keeps the record that alone names the tip, while a competing
tombstone that appeared after classification is the stronger evidence and keeps
the sweep moving. The recorded tip is checked before the write, so a collected
object is an absence to clear and a corrupt or non-commit object is a fault to
report. These tests also pin the listing that answers every orphan at once and
the generation tombstones a later incarnation retains beside the primary.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from git import Git

from git_donkey import stack_record_git, stack_record_ports, stack_writes
from tests.git_repo_helpers import config_section
from tests.unit.stack_store_helpers import (
    CHILD,
    EXPIRE,
    NEIGHBOUR,
    advance,
    anchor,
    backdate_tombstone,
    backdate_tombstone_ref,
    commit_on,
    delete_ref_surgically,
    make_record,
    make_repo,
    make_writer,
    namespace_violations,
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
    orphans = store.orphans()

    preview = store.preview_outcome(orphans)
    assert preview.cleared == (CHILD,), (
        "a dry run classifies a collected recorded tip as cleared, not rescued"
    )
    assert not preview.rescued, "the missing tip is not promised a tombstone"
    assert store.tombstone(CHILD) is None, "and the classification writes nothing"

    assert not store.sweep(orphans), (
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
