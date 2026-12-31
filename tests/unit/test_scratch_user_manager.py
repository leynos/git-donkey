"""Pass over the denied probes of the user manager and its PAM helper only.

A prepared process tree stands in for ``/proc``: the manager is PID 100 and
its helper PID 101, and every probe of either that the kernel would deny is
denied. Each rejected case plants one fault alone.
"""

import dataclasses
import functools
import os
import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import] - stands in for systemctl
import sys
import typing as typ
from pathlib import Path

import pytest

from git_donkey import scratch_process as processes
from git_donkey import scratch_recognition as recognition
from git_donkey import scratch_user_manager as users_manager
from git_donkey.scratch_blockers import Blocker, BlockerKind
from git_donkey.scratch_inspect import inspect_source
from git_donkey.scratch_recognition import Process
from tests.scratch_process_table import (
    CGROUP,
    HELPER,
    MANAGER,
    PAM,
    SYSTEMD,
    UID,
    DeniedTable,
    add_process,
    write_stat,
)


@pytest.fixture(autouse=True)
def _restore_table() -> typ.Iterator[None]:
    """Give each case the usual two denied processes."""
    denied, too_long = set(DeniedTable.denied), set(DeniedTable.too_long)
    yield
    DeniedTable.denied, DeniedTable.too_long = denied, too_long


@pytest.fixture
def procfs(tmp_path: Path) -> Path:
    """Return a table holding the manager and its helper."""
    (tmp_path / "task").mkdir()
    table = tmp_path / "proc"
    (table / "self/fd").mkdir(parents=True)
    (table / "self/mountinfo").touch()
    add_process(table, 100, SYSTEMD)
    add_process(table, 101, HELPER)
    return table


def test_the_table_denies_by_process_below_a_numbered_folder(tmp_path: Path) -> None:
    """A numbered folder above the table is not taken for a process."""
    procfs = tmp_path / "123" / "proc"
    for pid, facts in ((100, SYSTEMD), (101, HELPER), (102, HELPER)):
        (add_process(procfs, pid, facts) / "fd/3").symlink_to("/")
    table = DeniedTable(procfs)
    for pid in (100, 101):
        for link in ("cwd", "fd/3"):
            with pytest.raises(PermissionError):
                (table / str(pid) / link).readlink()
    assert (table / "102/cwd").readlink() == Path("/"), "102 is not denied"


def _recognizer(
    table: Path, ask: typ.Callable[[int], recognition.UserManager | recognition.Miss]
) -> typ.Callable[..., recognition.Recognized]:
    """Bind recognition to a question and to the reader of the table."""
    look = functools.partial(users_manager.reread, table)
    return functools.partial(recognition.recognize, uid=UID, ask=ask, reread=look)


def _reported(
    procfs: Path,
    manager: typ.Callable[[int], recognition.UserManager | recognition.Miss] | None,
    *,
    outcomes: list[str] | None = None,
    reviewed: tuple[int, ...] = (),
) -> list[Blocker]:
    """Inspect the task beside the table, or beside a stand-in for it."""
    table = procfs if isinstance(procfs, DeniedTable) else DeniedTable(procfs)
    report = inspect_source(
        procfs.parent / "task",
        procfs=table,
        scope=processes.Scope(UID, reviewed),
        recognize=None if manager is None else _recognizer(table, manager),
    )
    if outcomes is not None and report.recognition is not None:
        outcomes.append(report.recognition)
    return sorted(report.hazards, key=lambda blocker: blocker.reference)


def _map_the_task(proc: Path) -> None:
    """Show the process mapping the task directory itself."""
    task = (proc.parent.parent / "task").stat()
    device = f"{os.major(task.st_dev):02x}:{os.minor(task.st_dev):02x}"
    (proc / "maps").write_text(
        f"0-1 r--p 0 {device} {task.st_ino} /task\n", encoding="utf-8"
    )


def _answer(_: int) -> recognition.UserManager:
    """Report PID 100 as the manager."""
    return MANAGER


def _incomplete(*pids: int) -> list[Blocker]:
    """Name the processes left for the operator to review."""
    return [Blocker(BlockerKind.INCOMPLETE, str(pid)) for pid in pids]


def test_both_are_recognized(procfs: Path) -> None:
    """Neither needs a review, and without the question both still do."""
    assert _reported(procfs, _answer) == [], "both recognized"
    assert _reported(procfs, None) == _incomplete(100, 101), "as before"


def _rewrite(proc: Path, **changes: typ.Any) -> None:  # ruff: ignore[any-type]
    """Change one fact about a process."""
    if cgroup := changes.pop("cgroup", None):
        (proc / "cgroup").write_text(cgroup, encoding="utf-8")
    usual = SYSTEMD if proc.name == "100" else HELPER
    write_stat(proc, dataclasses.replace(usual, **changes))


_ELSEWHERE = f"0::{CGROUP}/app.slice/imposter.service\n"


_UNIT_LINE = f"0::{CGROUP}/init.scope\n"


@pytest.mark.parametrize(
    ("content", "recognized"),
    [
        (f"12:pids:/user.slice\n{_UNIT_LINE}1:name=systemd:/\n", True),
        (f"1:name=systemd:{CGROUP}/init.scope\n", False),
        (_ELSEWHERE, False),
        (f"0::/user.slice/user@{UID + 1}.service/init.scope\n", False),
        (f"0::{CGROUP}/init.scope/deeper\n", False),
        ("", False),
    ],
    ids=["hybrid", "version 1", "elsewhere", "another unit", "longer", "empty"],
)
@pytest.mark.parametrize("pid", [100, 101])
def test_only_a_whole_unified_line_places_a_process_in_the_unit(
    procfs: Path, pid: int, content: str, *, recognized: bool
) -> None:
    """The control group file is matched line by line."""
    (procfs / str(pid) / "cgroup").write_text(content, encoding="utf-8")

    # Refusing the manager takes its helper with it.
    refused = (pid, pid + 1) if pid == MANAGER.pid else (pid,)
    expected = [] if recognized else _incomplete(*refused)

    assert _reported(procfs, _answer) == expected, content


@pytest.mark.parametrize("name", ["cgroup", "stat"])
@pytest.mark.parametrize(("pid", "left"), [(100, (100, 101)), (101, (101,))])
def test_an_unreadable_fact_is_not_recognized(
    procfs: Path, pid: int, name: str, left: tuple[int, ...]
) -> None:
    """What cannot be read proves nothing."""
    (procfs / str(pid) / name).unlink()

    assert _reported(procfs, _answer) == _incomplete(*left), name


@pytest.mark.parametrize(("pid", "left"), [(100, (100, 101)), (101, (101,))])
def test_a_reused_pid_is_not_trusted(
    procfs: Path, pid: int, left: tuple[int, ...]
) -> None:
    """A later start time than the probed process's refuses the PID."""

    def replaced(uid: int) -> recognition.UserManager:
        """Let another process take the PID between the probes and now."""
        _rewrite(procfs / str(pid), started=900)
        return _answer(uid)

    assert _reported(procfs, replaced) == _incomplete(*left), "not the same"


class _Replacing(DeniedTable):
    """Replace the manager as soon as its control group has been read."""

    @typ.override
    def read_bytes(self) -> bytes:
        """Read, then let another process take the manager's PID."""
        content = super().read_bytes()
        if self.parts[-2:] == ("100", "cgroup"):
            _rewrite(Path(self.parent), started=900)
        return content


def test_a_process_replaced_while_it_is_read_is_not_trusted(procfs: Path) -> None:
    """The control group must belong to the instance that was identified."""
    found = _reported(_Replacing(procfs), _answer)

    assert found == _incomplete(100, 101), "replaced"


@pytest.mark.parametrize(
    ("name", "content"),
    [("stat", None), ("cgroup", None), ("cgroup", _ELSEWHERE)],
    ids=["stat unreadable", "cgroup unreadable", "another cgroup"],
)
def test_a_doubtful_real_helper_does_not_leave_a_false_one(
    procfs: Path, name: str, content: str | None
) -> None:
    """A candidate that cannot be confirmed still counts against the others."""
    add_process(procfs, 102, HELPER)
    DeniedTable.denied |= {"102"}
    fact = procfs / "101" / name
    if content is None:
        fact.unlink()
    else:
        fact.write_text(content, encoding="utf-8")

    assert _reported(procfs, _answer) == _incomplete(101, 102), "neither is trusted"


def test_an_unreadable_process_that_has_gone_changes_nothing(procfs: Path) -> None:
    """Only a process that is still there could be the real helper."""
    gone = procfs / "300"
    (gone / "fd").mkdir(parents=True)
    (gone / "maps").touch()
    (gone / "cwd").symlink_to("/")

    def exited(uid: int) -> recognition.UserManager:
        """Let the process with no identity exit before recognition."""
        shutil.rmtree(gone)
        return _answer(uid)

    assert _reported(procfs, exited) == [], "both still recognized"


def test_a_matching_process_is_passed_over_once_the_real_helper_has_gone(
    procfs: Path,
) -> None:
    """The accepted limit: nothing readable tells the two apart.

    With the real helper gone, a process with its name, parent, session and
    group is taken for it. Leaving one there takes a deliberate change to the
    account's own systemd configuration, or root, and whoever can do that can
    pass ``--reviewed-pid``. The check guards against mistakes.
    """
    shutil.rmtree(procfs / "101")
    add_process(procfs, 102, HELPER)
    DeniedTable.denied |= {"102"}

    assert _reported(procfs, _answer) == [], "the accepted limit"
    _map_the_task(procfs / "102")
    assert _reported(procfs, _answer) == [Blocker(BlockerKind.PROCESS, "102")], (
        "what can be seen of it still blocks"
    )


@pytest.mark.parametrize(
    ("fault", "outcome"),
    [
        (None, "recognized"),
        ("100", "manager_unconfirmed"),
        ("101", "helper_unconfirmed"),
    ],
)
def test_each_inspection_that_asks_records_one_outcome(
    procfs: Path, fault: str | None, outcome: str
) -> None:
    """The recorder is given one fixed category and nothing else."""
    if fault is not None:
        _rewrite(procfs / fault, session=99)
    outcomes: list[str] = []

    _reported(procfs, _answer, outcomes=outcomes)

    assert outcomes == [outcome], fault


@pytest.mark.parametrize("miss", ["no_systemctl", "query_failed", "answer_unusable"])
def test_a_missing_answer_is_recorded_and_changes_nothing(
    procfs: Path, miss: recognition.Miss
) -> None:
    """Why there is no answer is recorded; both processes are still reported."""
    outcomes: list[str] = []

    found = _reported(procfs, lambda _: miss, outcomes=outcomes)

    assert found == _incomplete(100, 101), miss
    assert outcomes == [miss], "the miss is the outcome"


def test_nothing_is_recorded_without_a_question(procfs: Path) -> None:
    """An inspection with no gap asks nothing and records nothing."""
    DeniedTable.denied = set()
    outcomes: list[str] = []

    _reported(procfs, _answer, outcomes=outcomes)

    assert not outcomes, "nothing was asked"


def test_systemd_elsewhere_is_still_a_gap(procfs: Path) -> None:
    """Running ``systemd --user`` in the group does not make it the manager."""
    add_process(procfs, 200, Process("systemd", parent=1, session=200, started=900))
    DeniedTable.denied |= {"200"}

    assert _reported(procfs, _answer) == _incomplete(200), "not the MainPID"


@pytest.mark.parametrize("pid", [100, 101])
def test_a_recognized_process_using_the_task_blocks(procfs: Path, pid: int) -> None:
    """Only the denial is passed over; what can be read is checked."""
    _map_the_task(procfs / str(pid))

    assert _reported(procfs, _answer) == [Blocker(BlockerKind.PROCESS, str(pid))], (
        "a mapped task file must still block"
    )


@pytest.mark.parametrize("pid", [100, 101])
def test_an_undecided_long_path_is_still_reported(procfs: Path, pid: int) -> None:
    """The exemption covers a denial, not a path that identity cannot place."""
    DeniedTable.too_long = {str(pid)}
    # A target on the task's device that is not the task cannot be placed.
    cwd = procfs / str(pid) / "cwd"
    cwd.unlink()
    cwd.symlink_to(procfs.parent)

    assert _reported(procfs, _answer) == _incomplete(pid), (
        "the long path must be reported"
    )


def test_the_question_is_asked_once_each_time_and_only_for_a_gap(
    procfs: Path,
) -> None:
    """Nothing is kept from one inspection to the next."""
    asked: list[int] = []

    def counting(uid: int) -> recognition.UserManager:
        """Note each question."""
        asked.append(uid)
        return _answer(uid)

    _reported(procfs, counting)
    _reported(procfs, counting)
    assert asked == [UID, UID], "once for each inspection"
    DeniedTable.denied = set()
    _reported(procfs, counting)
    assert asked == [UID, UID], "not without a gap"


@pytest.mark.parametrize(
    ("reviewed", "asked"),
    [((), 1), ((100,), 1), ((100, 101), 0)],
    ids=["none reviewed", "one reviewed", "all reviewed"],
)
def test_reviewed_gaps_alone_ask_nothing(
    procfs: Path, reviewed: tuple[int, ...], asked: int
) -> None:
    """The question and its record follow only from a gap still to review."""
    outcomes: list[str] = []

    _reported(procfs, _answer, outcomes=outcomes, reviewed=reviewed)

    assert len(outcomes) == asked, outcomes


@pytest.mark.parametrize(
    ("seen", "awaiting"),
    [
        ({"denied": True}, True),
        ({"denied": False}, False),
        ({"undecided": True}, False),
        ({"denied": True, "undecided": True}, False),
        ({"denied": True, "busy": True}, False),
    ],
    ids=["denied", "nothing", "undecided", "both", "in use"],
)
def test_only_a_bare_denial_awaits_an_exemption(
    seen: dict[str, bool], *, awaiting: bool
) -> None:
    """Nothing but a denial can be lifted, so nothing else calls for asking."""
    probed = processes.Seen(Path("/proc/100"), **{"busy": False} | seen)

    assert processes.Survey(seen=(probed,)).awaiting_review(()) is awaiting, seen


def _systemctl(directory: Path, body: str) -> Path:
    """Install a stand-in ``systemctl`` that runs ``body``."""
    script = directory / "systemctl"
    script.write_text(f"#!{sys.executable} -I\n{body}\n", encoding="utf-8")
    script.chmod(0o700)
    return script


_GOOD = {
    "MainPID": "100",
    "ControlGroup": CGROUP,
    "ActiveState": "active",
}


def _printing(properties: dict[str, str], *extra: str) -> str:
    """Print the properties as ``systemctl show`` does."""
    lines = [f"{name}={value}" for name, value in properties.items()]
    return f"print({chr(10).join([*lines, *extra])!r})"


def _query(
    script: Path, timeout: float = 30
) -> recognition.UserManager | recognition.Miss:
    """Ask through the stand-in."""
    return users_manager.query_user_manager(UID, candidates=[script], timeout=timeout)


def test_a_complete_answer_is_taken_by_name(tmp_path: Path) -> None:
    """Order and unknown properties do not matter."""
    reordered = dict(reversed(_GOOD.items()))
    script = _systemctl(tmp_path, _printing(reordered, "Other=1"))

    assert _query(script) == MANAGER, "a good answer"


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(_printing(_GOOD) + "\nraise SystemExit(1)", id="failing"),
        pytest.param(_printing(_GOOD | {"ActiveState": "inactive"}), id="inactive"),
        pytest.param(_printing(_GOOD | {"MainPID": "0"}), id="no main PID"),
        pytest.param(_printing(_GOOD | {"MainPID": "1x"}), id="non-numeric"),
        pytest.param(_printing(_GOOD | {"MainPID": "-100"}), id="negative"),
        pytest.param(_printing(_GOOD | {"MainPID": "1" * 5000}), id="too long"),
        pytest.param(_printing(_GOOD, "MainPID=101"), id="repeated"),
        pytest.param(
            _printing({k: v for k, v in _GOOD.items() if k != "MainPID"}),
            id="missing",
        ),
        pytest.param(
            _printing(_GOOD | {"ControlGroup": f"/user.slice/user@{UID + 1}.service"}),
            id="another unit",
        ),
    ],
)
def test_an_untrustworthy_answer_is_no_answer(tmp_path: Path, body: str) -> None:
    """Every doubtful answer leaves the manager unrecognized."""
    expected = "query_failed" if "SystemExit" in body else "answer_unusable"

    assert _query(_systemctl(tmp_path, body)) == expected, body


def test_a_slow_answer_is_no_answer(tmp_path: Path) -> None:
    """The question has a time limit."""
    body = f"import time\ntime.sleep(60)\n{_printing(_GOOD)}"

    assert _query(_systemctl(tmp_path, body), timeout=0.5) == "query_failed", "slow"


def test_no_systemctl_is_no_answer(tmp_path: Path) -> None:
    """A host without systemd has nothing to ask."""
    assert _query(tmp_path / "systemctl") == "no_systemctl", "absent"


def test_inherited_variables_do_not_reach_systemctl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A caller's environment cannot send the question to another bus."""
    for name in (
        "DBUS_SYSTEM_BUS_ADDRESS",
        "SYSTEMD_BUS_ADDRESS",
        "SYSTEMCTL_FORCE_BUS",
        "LANG",
        "PATH",
    ):
        monkeypatch.setenv(name, "hostile")
    seen = tmp_path / "environment"
    body = (
        "import os, pathlib\n"
        f"pathlib.Path({str(seen)!r}).write_text(repr(dict(os.environ)))\n"
        f"{_printing(_GOOD)}"
    )

    assert _query(_systemctl(tmp_path, body)) == MANAGER, "answered"
    assert seen.read_text(encoding="utf-8") == "{'LC_ALL': 'C'}", "clean"


@pytest.mark.parametrize("present", ["/usr/bin/systemctl", "/bin/systemctl", None])
def test_only_the_system_s_own_systemctl_is_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, present: str | None
) -> None:
    """An account cannot answer for systemd with a ``systemctl`` of its own."""
    _systemctl(tmp_path, _printing(_GOOD))
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "is_file", lambda path: str(path) == present)
    asked: list[str] = []

    def answer(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        """Note the program, and answer as an active manager would."""
        asked.append(command[0])
        lines = [f"{name}={value}" for name, value in _GOOD.items()]
        return subprocess.CompletedProcess(command, 0, "\n".join(lines), "")

    monkeypatch.setattr(subprocess, "run", answer)

    found = users_manager.query_user_manager(UID)

    assert asked == ([] if present is None else [present]), "a fixed path or none"
    assert found == ("no_systemctl" if present is None else MANAGER), found


def test_this_host_s_user_manager_needs_no_review(tmp_path: Path) -> None:
    """Against the real ``/proc``, neither process is left to the operator."""
    manager = users_manager.query_user_manager(UID)
    if isinstance(manager, str):
        pytest.skip(f"no user manager here: {manager}")
    scope = processes.Scope(UID)
    before = inspect_source(tmp_path, procfs=Path("/proc"), scope=scope).hazards
    if Blocker(BlockerKind.INCOMPLETE, str(manager.pid)) not in before:
        pytest.skip("the user manager can be read here")
    helpers = {
        str(path.name)
        for path in Path("/proc").iterdir()
        if path.name.isdecimal()
        and (facts := users_manager.process(path)) is not None
        and (facts.comm, facts.parent) == (PAM, manager.pid)
    }
    recognize = _recognizer(Path("/proc"), users_manager.query_user_manager)

    after = inspect_source(
        tmp_path, procfs=Path("/proc"), scope=scope, recognize=recognize
    ).hazards

    pids = {blocker.reference for blocker in after}
    assert not pids & {str(manager.pid), *helpers}, after
