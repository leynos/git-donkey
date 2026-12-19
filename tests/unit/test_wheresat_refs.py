"""The adapter operation-id rule combines the domain alphabet and Git ref rules.

The pure domain rule accepts dots anywhere after the first character, so names
such as ``a..b`` and ``a.`` survive it. The Git adapter that builds per-run ref
namespaces applies Git's own ref-path rules before an id reaches a ref, and
these cases pin that combined check.
"""

from __future__ import annotations

import pytest

from git_donkey.wheresat_refs import validate_operation_id


@pytest.mark.parametrize(
    ("op_id", "reason"),
    [
        ("a..b", "it holds '..'"),
        ("a.", "it ends with '.'"),
        ("a.lock", "a path component ends with '.lock'"),
    ],
)
def test_an_operation_id_git_would_refuse_is_refused(op_id: str, reason: str) -> None:
    """An id that is not a Git ref path component is refused by the adapter."""
    with pytest.raises(ValueError, match=reason) as refusal:
        validate_operation_id(op_id)

    assert "invalid operation id" in str(refusal.value), (
        "the refusal names the id that could not name a run's namespace"
    )


def test_a_well_formed_operation_id_passes_both_rules() -> None:
    """An id accepted by both rules is returned unchanged."""
    assert validate_operation_id("read_only.run") == "read_only.run", (
        "the validated operation id should be returned unchanged"
    )
