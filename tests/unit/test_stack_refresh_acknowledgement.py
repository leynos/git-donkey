"""Preserve published records when the final write acknowledgement fails.

Use real Git writes before injecting failure or cancellation at the wrapper's
return boundary. Probe failures are distinct from known incomplete publication,
so neither an observed commit nor an unknown outcome is rolled back.
"""

from __future__ import annotations

import contextlib
import dataclasses
import typing as typ
from unittest import mock

import pytest
from git import Git, GitCommandError

from git_donkey import stack_record_ports, stack_records, stack_store, stack_writes
from tests.unit.stack_store_helpers import CHILD, make_writer
from tests.unit.test_stack_refresh_intervals import _END, _new_case

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from git import Repo


@dataclasses.dataclass(slots=True)
class _AppliedFailure:
    """Inject errors only after the primary evidence is physically published."""

    failure: str
    unavailable: bool
    applied: bool = False

    @contextlib.contextmanager
    def install(self) -> cabc.Generator[None]:
        """Patch wrapper acknowledgement and the optional publication probe."""
        original_call = Git._call_process
        original_read = stack_store.GitStackRecordReader.read

        def invoke(client: Git, method: str, *args: object, **kwargs: object) -> object:
            """Apply the real Git config command before failing its acknowledgement."""
            result = original_call(client, method, *args, **kwargs)
            self._fail_if_primary(method, args)
            return result

        def read(
            store: stack_store.GitStackRecordReader, branch: str
        ) -> stack_records.RecordResult:
            """Make only the post-application read unavailable when requested."""
            self._check_probe()
            return original_read(store, branch)

        with (
            mock.patch.object(Git, "_call_process", invoke),
            mock.patch.object(stack_store.GitStackRecordReader, "read", read),
        ):
            yield

    def _fail_if_primary(self, method: str, args: tuple[object, ...]) -> None:
        """Fail acknowledgement once the bound evidence was actually written."""
        if not _is_primary(method, args) or self.applied:
            return
        self.applied = True
        if self.failure == "interrupt":
            interruption = "interrupted after publication"
            raise KeyboardInterrupt(interruption)
        command = "git config"
        diagnostic = "Git reported failure after publication"
        raise GitCommandError(command, 128, stderr=diagnostic)

    def _check_probe(self) -> None:
        """Refuse only an unavailable post-publication probe."""
        if self.applied and self.unavailable:
            message = "private probe diagnostic"
            raise stack_record_ports.StackRecordError(message)


def _is_primary(method: str, args: tuple[object, ...]) -> bool:
    """Recognize the actual versioned evidence write among Git operations."""
    return method == "config" and any(
        isinstance(value, str) and value.startswith("stack-record-refreshed@v1:")
        for value in args
    )


def _refresh(
    repo: Repo, old: stack_records.StackRecord, update: stack_records.StackRecord
) -> str | None:
    """Run the production writer over the fixture's actual Git record."""
    return stack_writes.GitStackRecordWriter(repo, refresh_clock=lambda: _END).refresh(
        update, old.base, expected_record=old
    )


@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("unavailable", [False, True])
@pytest.mark.parametrize("failure", ["interrupt", "error"])
def test_applied_evidence_survives_failed_acknowledgement(
    tmp_path: Path,
    failure: str,
    *,
    changed: bool,
    unavailable: bool,
) -> None:
    """The primary commit survives failure whether its boundary changed or not."""
    repo, old, update = _new_case(tmp_path)
    if not changed:
        update = dataclasses.replace(update, base=old.base)
    injected = _AppliedFailure(failure, unavailable)
    with injected.install():
        if failure == "interrupt":
            with pytest.raises(KeyboardInterrupt) as interrupted:
                _refresh(repo, old, update)
            assert str(interrupted.value) == "interrupted after publication", (
                "the original cancellation survives"
            )
            expected_note = "could not be verified" if unavailable else "committed"
            assert any(expected_note in note for note in interrupted.value.__notes__), (
                "cancellation distinguishes confirmed and unknown publication"
            )
        elif unavailable:
            with pytest.raises(stack_record_ports.StackRecordError) as uncertain:
                _refresh(repo, old, update)
            assert isinstance(
                uncertain.value, stack_record_ports.StackRecordPublicationUncertainError
            ), "unknown publication has a distinct error type"
            assert "could not be verified" in str(uncertain.value), (
                "unknown publication is explicit"
            )
            assert "private probe diagnostic" not in str(uncertain.value), (
                "probe diagnostics stay private"
            )
        else:
            warning = _refresh(repo, old, update)
            assert isinstance(warning, str), (
                "confirmed publication reports a safe acknowledgement warning"
            )
            assert "committed" in warning, warning
    assert injected.applied, "the failure followed the real evidence write"
    assert make_writer(repo).read(CHILD) == update, (
        "the committed primary is never rolled back"
    )
