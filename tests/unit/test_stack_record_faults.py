"""Direct checks of the stack-record failure vocabulary and Git diagnostics."""

from __future__ import annotations

import pytest
from git import GitCommandError

from git_donkey import stack_record_faults, stack_record_ports


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (
            stack_record_ports.StackRecordConflictError("the record moved"),
            "stack_record_conflict",
        ),
        (
            ValueError("the branch name is not a ref component"),
            "stack_record_malformed",
        ),
        (GitCommandError("git", 128), "git_command_error"),
        (stack_record_ports.StackRecordError("the store refused"), None),
        (RuntimeError("an unclassified failure"), None),
    ],
)
def test_refusal_kind_names_each_store_failure_and_the_unclassified_one(
    failure: BaseException, expected: str | None
) -> None:
    """Each refusal class maps to its bounded kind, and an unknown one to nothing."""
    assert stack_record_faults.refusal_kind(failure) == expected, (
        f"expected {failure!r} to map to {expected!r}"
    )


def test_git_failure_reports_the_first_reported_line() -> None:
    """Git's first diagnostic line is preferred to the command's exit status."""
    failure = GitCommandError("git", 128)
    failure.stderr = " fatal: unable to write ref\nsecond line"

    assert stack_record_faults.git_failure(failure) == "fatal: unable to write ref", (
        "the first stderr line should be the reported diagnostic"
    )


def test_git_failure_falls_back_to_the_exit_status_without_stderr() -> None:
    """An empty diagnostic is rendered as the status that ended the command."""
    failure = GitCommandError("git", 128)
    failure.stderr = ""

    assert stack_record_faults.git_failure(failure) == "git exited with status 128", (
        "the exit status should be reported when stderr is empty"
    )
