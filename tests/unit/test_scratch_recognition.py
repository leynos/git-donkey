"""Decide recognition from facts held in memory.

The manager is PID 100 and its helper PID 101. A mapping stands in for what a
second look at each process shows, so no process tree is needed. Each rejected
case plants one fault alone.
"""

import dataclasses

import pytest

from git_donkey import scratch_recognition as recognition
from git_donkey.scratch_recognition import Process, Reading
from tests.scratch_process_table import CGROUP, HELPER, MANAGER, SYSTEMD, UID

_GROUPS = (f"0::{CGROUP}/init.scope",)
_ELSEWHERE = (f"0::{CGROUP}/app.slice/imposter.service",)
_VERSION_ONE = (f"1:name=systemd:{CGROUP}/init.scope",)


def _table() -> dict[int, tuple[Process, tuple[str, ...]]]:
    """Hold the manager and its helper, each in the unit's group."""
    return {100: (SYSTEMD, _GROUPS), 101: (HELPER, _GROUPS)}


def _recognize(
    table: dict[int, tuple[Process, tuple[str, ...]]],
    answer: recognition.UserManager | recognition.Miss = MANAGER,
) -> recognition.Recognized:
    """List the table, then look at it again unchanged."""

    def look(pid: int) -> Reading:
        """Show what was listed."""
        facts, groups = table[pid]
        return Reading(alive=True, identity=facts, groups=groups)

    listed = {pid: facts for pid, (facts, _) in table.items()}
    return recognition.recognize(listed, UID, lambda _: answer, look)


def test_both_are_recognized() -> None:
    """Every fact holds."""
    assert _recognize(_table()) == recognition.Recognized(
        frozenset({100, 101}), "recognized"
    ), "both"


@pytest.mark.parametrize(
    ("fact", "value"),
    [
        ("parent", 2),
        ("session", 99),
        ("groups", _ELSEWHERE),
        ("groups", _VERSION_ONE),
    ],
    ids=["parent", "session", "cgroup", "cgroup version 1"],
)
def test_a_rejected_manager_takes_the_helper_with_it(
    fact: str, value: int | tuple[str, ...]
) -> None:
    """Each wrong fact alone refuses both processes."""
    found = _recognize(_faulted(100, fact, value))

    assert found == recognition.Recognized(frozenset(), "manager_unconfirmed"), fact


@pytest.mark.parametrize(
    ("fact", "value"),
    [("comm", "sd-pam"), ("parent", 1), ("session", 101), ("groups", _ELSEWHERE)],
    ids=["name", "parent", "session", "cgroup"],
)
def test_a_rejected_helper_leaves_the_manager_recognized(
    fact: str, value: str | int | tuple[str, ...]
) -> None:
    """Each wrong fact alone refuses the helper."""
    found = _recognize(_faulted(101, fact, value))

    assert found == recognition.Recognized(frozenset({100}), "helper_unconfirmed"), fact


def _faulted(
    pid: int, fact: str, value: str | int | tuple[str, ...]
) -> dict[int, tuple[Process, tuple[str, ...]]]:
    """Change one fact about one process."""
    table = _table()
    facts, groups = table[pid]
    if isinstance(value, tuple):
        table[pid] = facts, value
    else:
        table[pid] = dataclasses.replace(facts, **{fact: value}), groups
    return table


def test_two_helpers_are_both_refused() -> None:
    """A second candidate leaves the operator to tell them apart."""
    found = _recognize(_table() | {102: (HELPER, _GROUPS)})

    assert found.exempt == {100}, "ambiguous"


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        ("query_failed", "query_failed"),
        (recognition.UserManager(999, CGROUP), "manager_unconfirmed"),
    ],
    ids=["no answer", "another PID"],
)
def test_without_an_answer_nothing_is_passed_over(
    answer: recognition.UserManager | recognition.Miss,
    outcome: recognition.Recognition,
) -> None:
    """Neither process is passed over."""
    found = _recognize(_table(), answer)

    assert found == recognition.Recognized(frozenset(), outcome), answer
