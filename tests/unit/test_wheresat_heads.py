"""Unit tests for the parent-head ladder's branch identity.

The tombstone and the remote-tracking ref are keyed by a branch's own name, so
the identity the ladder searches by is derived from the record rather than used
as stored. The rest of the ladder is covered where it is reached:
``test_wheresat_parent_head`` drives the fetch and the cache, and the gate
suites drive what a recovered head is weighed against.
"""

from __future__ import annotations

from git_donkey import stack_records, wheresat_heads


def _record(parent: str) -> stack_records.StackRecord:
    """Return a child's record naming ``parent`` as its stack parent."""
    return stack_records.StackRecord(
        branch="child",
        parent=stack_records.StackParent(branch=parent, pull_request=None),
        base="0" * 40,
        recorded_from="0" * 40,
        evidence=stack_records.EVIDENCE_BIRTH,
    )


def test_a_qualified_parent_ref_names_the_branch_it_qualifies() -> None:
    """A record storing ``refs/heads/topic`` names the branch ``topic``.

    The tombstone and the remote-tracking ref are keyed by the branch's own
    name, so a record that stored a qualified spelling would look under
    ``refs/stack-tombstones/refs/heads/topic`` and miss the tip ``git plonk``
    preserved for ``topic``. The stored spelling is kept; only the identity the
    ladder searches by is derived from it.
    """
    assert wheresat_heads.parent_branch(_record("refs/heads/topic")) == "topic", (
        "the branch identity is what the tombstone and the ref are keyed by"
    )


def test_a_plain_parent_ref_is_returned_unchanged() -> None:
    """A record naming a bare branch is not rewritten."""
    assert wheresat_heads.parent_branch(_record("topic")) == "topic", (
        "a bare branch name is already the identity and is returned as given"
    )


def test_a_remote_qualified_parent_names_no_local_branch() -> None:
    """A remote-qualified parent must not select an unrelated local branch.

    ``refs/remotes/origin/topic`` names a remote-tracking ref, not the local
    branch ``topic``. Decoding the ``refs/heads/`` prefix only is what keeps a
    remote-qualified record from resolving to a same-named local branch's
    tombstone.
    """
    assert wheresat_heads.parent_branch(_record("refs/remotes/origin/topic")) is None, (
        "a remote-tracking parent is not a local branch's identity"
    )
