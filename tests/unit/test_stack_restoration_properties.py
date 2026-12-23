"""Preserve repeated configuration values across successful restoration.

Generate stored key/value sequences for the pure restoration callback contract.
The real Git failure and partial-state checks remain in test_stack_record_rollback;
this module varies ordering, multiplicity and values without filesystem state.
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from git_donkey import stack_record_git, stack_record_refresh


@given(
    entries=st.lists(
        st.tuples(
            st.sampled_from(tuple(key.value for key in stack_record_git.RecordKey)),
            st.text(max_size=30),
        ),
        max_size=20,
    )
)
def test_configuration_restoration_preserves_generated_repeated_values(
    entries: list[tuple[str, str]],
) -> None:
    """Restoration retains order and multiplicity for arbitrary stored values."""
    actual = {key.value: ["partial write"] for key in stack_record_git.RecordKey}
    expected: dict[str, list[str]] = {}
    for key, value in entries:
        expected.setdefault(key, []).append(value)

    def unset(key: str) -> None:
        """Clear the interrupted field before restoring its previous values."""
        actual.pop(key, None)

    def add(key: str, value: str) -> None:
        """Retain each repeated value in its original relative order."""
        actual.setdefault(key, []).append(value)

    restored = stack_record_refresh.restore_configuration(
        entries, unset=unset, add=add, can_publish=True
    )
    assert restored, "every supplied repair operation completed"
    assert actual == expected, "repeated values survive restoration without collapsing"
