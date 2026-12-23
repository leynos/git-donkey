"""Keep restoration state in the port and operator wording in its renderer.

A domain error retains its original message, arguments and cause regardless of
repair state. The outer renderer adds rollback guidance for command callers
without mutating that error or giving the domain an adapter dependency.
"""

from __future__ import annotations

import pytest

from git_donkey import stack_record_ports, stack_record_refresh_messages


@pytest.mark.parametrize("complete", [None, False, True])
def test_error_rendering_keeps_typed_state_out_of_the_domain_message(
    *, complete: bool | None
) -> None:
    """Only the adapter adds operator guidance for incomplete restoration."""
    message = "original write failure"
    error = stack_record_ports.StackRecordError(message)
    cause = ValueError("original cause")
    error.__cause__ = cause
    error.restoration_complete = complete
    assert str(error) == message, "the domain error keeps the original diagnostic"
    rendered = stack_record_refresh_messages.error_text(error)
    assert rendered.startswith(message), "the renderer retains the primary failure"
    assert ("Rollback incomplete" in rendered) is (complete is False), (
        "the renderer alone adds guidance from typed incomplete state"
    )
    assert error.args == (message,), "rendering does not replace the original arguments"
    assert error.__cause__ is cause, "rendering does not replace the original cause"
    assert str(error) == message, "rendering does not mutate the domain error"
