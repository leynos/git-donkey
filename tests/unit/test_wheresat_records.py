"""The pure wheresat vocabulary owns the operation-id alphabet.

An operation id names the per-run evidence namespace, so the pure alphabet rule
is domain logic shared by the command-line check and the ref builder. The Git
ref-path rule layered on top is tested with the adapter in
``test_wheresat_refs.py``. The checks here pin the accepted alphabet and the
refusal reasons.

Usage
-----
Run this module directly with pytest::

    python -m pytest -k test_wheresat_records -q
"""

from __future__ import annotations

import pytest

from git_donkey.wheresat_records import validate_op_id


@pytest.mark.parametrize(
    "op_id",
    ["a", "run-1", "read_only.run", "A1", "a" * 64],
)
def test_a_well_formed_operation_id_is_returned(op_id: str) -> None:
    """An id in the accepted alphabet and length is returned unchanged."""
    assert validate_op_id(op_id) == op_id, (
        "the validated operation id should be returned unchanged"
    )


@pytest.mark.parametrize(
    ("op_id", "reason"),
    [
        ("", "invalid operation id ''"),
        ("../escape", "an op-id must start with a letter or digit"),
        ("-dash", "an op-id must start with a letter or digit"),
        ("colon:name", "an op-id must start with a letter or digit"),
        ("line\nbreak", "an op-id must start with a letter or digit"),
        ("a" * 65, "in at most 64 characters"),
    ],
)
def test_an_operation_id_that_could_escape_a_namespace_is_refused(
    op_id: str, reason: str
) -> None:
    """Every way an op-id can escape or nest a namespace is refused."""
    with pytest.raises(ValueError, match=reason):
        validate_op_id(op_id)
