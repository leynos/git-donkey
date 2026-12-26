"""Check recognition for any process table and any answer from ``systemctl``.

Facts are drawn from small ranges, so that right and wrong values are both
common, and the expected outcome is stated from the drawn facts.
"""

import os
import tempfile
from pathlib import Path

from hypothesis import event, example, given
from hypothesis import strategies as st

from git_donkey import scratch_user_manager as users_manager
from git_donkey.scratch_user_manager import Process, UserManager

_UID = os.getuid()
_CGROUP = f"/user.slice/user-{_UID}.slice/user@{_UID}.service"
_PAM = "(sd-pam)"
_MANAGER = UserManager(100, _CGROUP)

# Per PID: the facts in ``stat``; whether its control group is the unit's,
# another's or unreadable; and whether its identity is the one probed, has
# changed, cannot be read, or belonged to a process that has gone.
type _Entry = tuple[str, int, int, str, str]

_ENTRY = st.tuples(
    st.sampled_from([_PAM, "systemd"]),
    st.sampled_from([1, 100]),
    st.sampled_from([99, 100]),
    st.sampled_from(["unit", "other", "unreadable"]),
    st.sampled_from(["same", "changed", "unreadable", "gone"]),
)
_MANAGES = ("systemd", 1, 100, "unit", "same")
_HELPS = (_PAM, 100, 100, "unit", "same")
# The right facts are offered outright as well, or recognition is rarely drawn.
_TABLE = st.dictionaries(
    st.sampled_from([100, 101, 102]),
    st.one_of(st.just(_MANAGES), st.just(_HELPS), _ENTRY),
    max_size=3,
)


def _lay_out(proc: Path, entry: _Entry) -> Process | None:
    """Make one process's directory, and return what was listed for it."""
    comm, parent, session, group, identity = entry
    if identity == "gone":
        return None
    proc.mkdir()
    if group != "unreadable":
        leaf = "init.scope" if group == "unit" else "app.slice"
        (proc / "cgroup").write_text(f"0::{_CGROUP}/{leaf}\n", encoding="utf-8")
    if identity == "unreadable":
        return None
    zeros = " ".join("0" * 15)
    line = f"{proc.name} ({comm}) S {parent} {session} {session} {zeros} 500 0\n"
    (proc / "stat").write_text(line, encoding="utf-8")
    return Process(comm, parent, session, 500 if identity == "same" else 400)


def _write(root: Path, table: dict[int, _Entry]) -> dict[Path, Process | None]:
    """Lay the table out, and return what was listed before the probes."""
    return {
        root / str(pid): _lay_out(root / str(pid), entry)
        for pid, entry in table.items()
    }


def _claims(entry: _Entry) -> bool:
    """Tell whether an entry was listed with the helper's facts."""
    return entry[4] != "gone" and entry[:3] == _HELPS[:3]


def _expected_helpers(table: dict[int, _Entry]) -> set[str]:
    """State which helper is recognized beside the real manager."""
    if any(entry[4] == "unreadable" for entry in table.values()):
        return set()
    candidates = [pid for pid, entry in table.items() if _claims(entry)]
    confirmed = len(candidates) == 1 and table[candidates[0]] == _HELPS
    return {str(candidates[0])} if confirmed else set()


def _expected(table: dict[int, _Entry]) -> set[str]:
    """State who is recognized when PID 100 is reported as the manager."""
    main = table.get(100)
    if main is None or main[1:] != _MANAGES[1:]:
        return set()
    return {"100", *_expected_helpers(table)}


@given(table=_TABLE)
@example(table={100: _MANAGES, 101: _HELPS})
@example(table={100: _MANAGES, 101: _HELPS, 102: _HELPS})
@example(table={101: _HELPS})
# One wrong fact each: parent, session, group and instance.
@example(table={100: ("systemd", 100, 100, "unit", "same"), 101: _HELPS})
@example(table={100: ("systemd", 1, 99, "unit", "same"), 101: _HELPS})
@example(table={100: ("systemd", 1, 100, "other", "same"), 101: _HELPS})
@example(table={100: ("systemd", 1, 100, "unit", "changed"), 101: _HELPS})
# A doubtful real helper beside a matching one, and one that has gone.
@example(table={100: _MANAGES, 101: (_PAM, 100, 100, "other", "same"), 102: _HELPS})
@example(
    table={100: _MANAGES, 101: (_PAM, 100, 100, "unreadable", "same"), 102: _HELPS}
)
@example(
    table={100: _MANAGES, 101: (_PAM, 100, 100, "unit", "unreadable"), 102: _HELPS}
)
@example(table={100: _MANAGES, 101: (_PAM, 100, 100, "unit", "gone"), 102: _HELPS})
def test_only_the_manager_and_one_helper_are_recognized(
    table: dict[int, _Entry],
) -> None:
    """Every fact must hold, and doubt about the helper refuses it."""
    with tempfile.TemporaryDirectory() as directory:
        listed = _write(Path(directory), table)

        choice = users_manager.choose(listed, _MANAGER)
        confirmed = users_manager.confirm_in_proc(listed, choice, _CGROUP)

    found, _ = users_manager.assess(confirmed)

    expected = _expected(table)
    event(f"recognized {len(expected)}")
    assert {path.name for path in found} == expected, table


# Values for each property: those that may be taken, then those that must not.
_TOO_LONG = "1" * 5000
_VALUES = {
    "MainPID": (
        ["2", "100", "4194304"],
        ["0", "1", "-5", "+5", " 100", "1x", "", "\u0661\u0660\u0660", _TOO_LONG],
    ),
    "ControlGroup": (
        [_CGROUP, f"/user@{_UID}.service"],
        [
            f"/user.slice/user@{_UID + 1}.service",
            f"user@{_UID}.service",
            f"{_CGROUP}/x",
            "",
        ],
    ),
    "ActiveState": (["active"], ["inactive", "activating", "active ", ""]),
}
_UNKNOWN = ["", "Other=1", "MainPID", "mainpid=100", "=active"]

# What was drawn for one property: each value, and whether it may be taken.
type _Drawn = dict[str, list[tuple[str, bool]]]


def _occurrences(name: str) -> st.SearchStrategy[list[tuple[str, bool]]]:
    """Draw a property missing, once or repeated; mostly once and good."""
    good, bad = _VALUES[name]
    value = st.one_of(
        st.sampled_from([(item, True) for item in good]),
        st.sampled_from([(item, False) for item in bad]),
    )
    return st.one_of(
        st.lists(value, min_size=1, max_size=1), st.lists(value, max_size=2)
    )


_ANSWERS = st.fixed_dictionaries({name: _occurrences(name) for name in _VALUES})


def _drawn(pid: str, group: str = _CGROUP, state: str = "active") -> _Drawn:
    """Spell out one complete answer for an example."""
    values = zip(_VALUES, (pid, group, state), strict=True)
    return {name: [(value, value in _VALUES[name][0])] for name, value in values}


def _lines(answer: _Drawn) -> list[str]:
    """Write the drawn values as ``systemctl show`` does."""
    return [f"{name}={value}" for name in answer for value, _ in answer[name]]


def _case(answer: _Drawn) -> tuple[_Drawn, list[str]]:
    """Pair an example with its lines in the order drawn."""
    return answer, _lines(answer)


# What was drawn, and its lines among unknown ones in any order.
_CASES = st.tuples(_ANSWERS, st.lists(st.sampled_from(_UNKNOWN), max_size=2)).flatmap(
    lambda drawn: st.tuples(
        st.just(drawn[0]), st.permutations(_lines(drawn[0]) + drawn[1])
    )
)


@given(case=_CASES)
@example(case=_case(_drawn("100")))
@example(case=_case(_drawn(_TOO_LONG)))
@example(case=_case(_drawn("100", state="inactive")))
@example(case=_case(_drawn("100", group=f"/user.slice/user@{_UID + 1}.service")))
@example(case=_case(_drawn("100") | {"MainPID": [("100", True), ("100", True)]}))
def test_an_answer_is_taken_only_when_complete_and_well_formed(
    case: tuple[_Drawn, list[str]],
) -> None:
    """Each property once, a real PID, this account's unit and an active state."""
    answer, lines = case
    taken = all(len(drawn) == 1 and drawn[0][1] for drawn in answer.values())
    event("taken" if taken else "refused")
    expected = None
    if taken:
        pid, group = answer["MainPID"][0][0], answer["ControlGroup"][0][0]
        expected = UserManager(int(pid), group)

    assert users_manager._answer("\n".join(lines), _UID) == expected, lines


@given(
    name=st.text(st.sampled_from("a1 ()\n-"), max_size=15),
    parent=st.integers(0, 4_194_304),
    session=st.integers(0, 4_194_304),
    started=st.integers(0, 2**63),
)
@example(name="(sd-pam)", parent=1, session=1, started=1)
@example(name="a) S 1 2 (b", parent=7, session=8, started=9)
@example(name="two\nlines )", parent=7, session=8, started=9)
def test_a_stat_line_yields_the_name_however_it_is_spelt(
    name: str, parent: int, session: int, started: int
) -> None:
    """Brackets, spaces and newlines in a name do not shift the fields."""
    zeros = " ".join("0" * 15)
    line = f"42 ({name}) S {parent} 3 {session} {zeros} {started} 0\n"
    with tempfile.TemporaryDirectory() as directory:
        (Path(directory) / "stat").write_bytes(line.encode())

        found = users_manager.process(Path(directory))

    assert found == Process(name, parent, session, started), line
