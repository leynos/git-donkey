"""Pass over the denied probes of the user manager and its PAM helper only.

A prepared process tree stands in for ``/proc``: the manager is PID 100 and
its helper PID 101, and every probe of either that the kernel would deny is
denied. Each rejected case plants one fault alone.
"""

import dataclasses
import errno
import logging
import os
import shutil
import sys
import typing as typ
from pathlib import Path

import pytest

from git_donkey import scratch_process as processes
from git_donkey import scratch_user_manager as users_manager
from git_donkey.scratch_blockers import Blocker, BlockerKind
from git_donkey.scratch_user_manager import Process

_UID = os.getuid()
_CGROUP = f"/user.slice/user-{_UID}.slice/user@{_UID}.service"
MANAGER = users_manager.UserManager(100, _CGROUP)
_PAM = "(sd-pam)"


class DeniedTable(Path):
    """Deny what the kernel denies, or what a case asks for."""

    denied: typ.ClassVar[set[str]] = {"100", "101"}
    too_long: typ.ClassVar[set[str]] = set()

    @typ.override
    def readlink(self) -> typ.Self:
        """Refuse the links of the denied processes."""
        pid = next((part for part in self.parts if part.isdecimal()), "")
        if self.name == "cwd" and pid in self.too_long:
            raise OSError(errno.ENAMETOOLONG, "File name too long")
        if pid in self.denied:
            raise PermissionError
        return super().readlink()


@pytest.fixture(autouse=True)
def _restore_table() -> typ.Iterator[None]:
    """Give each case the usual two denied processes."""
    denied, too_long = set(DeniedTable.denied), set(DeniedTable.too_long)
    yield
    DeniedTable.denied, DeniedTable.too_long = denied, too_long


_GROUP = f"0::{_CGROUP}/init.scope\n"
_SYSTEMD = Process("systemd", parent=1, session=100, started=500)
_HELPER = Process(_PAM, parent=100, session=100, started=500)


def _write(proc: Path, facts: Process) -> None:
    """Write a ``stat`` line holding the facts recognition reads."""
    zeros = " ".join("0" * 15)
    line = f"{proc.name} ({facts.comm}) S {facts.parent} {facts.session} "
    line += f"{facts.session} {zeros} {facts.started} 0\n"
    (proc / "stat").write_text(line, encoding="utf-8")


def add_process(procfs: Path, pid: int, facts: Process) -> Path:
    """Add one process to the table, in the manager's control group."""
    proc = procfs / str(pid)
    (proc / "fd").mkdir(parents=True)
    (proc / "maps").touch()
    (proc / "cwd").symlink_to("/")
    (proc / "cgroup").write_text(_GROUP, encoding="utf-8")
    _write(proc, facts)
    return proc


@pytest.fixture
def procfs(tmp_path: Path) -> Path:
    """Return a table holding the manager and its helper."""
    table = tmp_path / "proc"
    (table / "self/fd").mkdir(parents=True)
    add_process(table, 100, _SYSTEMD)
    add_process(table, 101, _HELPER)
    return table


def _reported(
    procfs: Path,
    manager: typ.Callable[[int], users_manager.UserManager | users_manager.Miss] | None,
    *,
    identities: set[tuple[int, int]] | None = None,
) -> list[Blocker]:
    """Inspect the table for a task beside it."""
    scope = processes.Scope(_UID, manager=manager)
    blockers = processes.users(
        procfs.parent / "task", identities or set(), DeniedTable(procfs), scope
    )
    return sorted(blockers, key=lambda blocker: blocker.reference)


def _answer(_: int) -> users_manager.UserManager:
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
    usual = _SYSTEMD if proc.name == "100" else _HELPER
    _write(proc, dataclasses.replace(usual, **changes))


_ELSEWHERE = f"0::{_CGROUP}/app.slice/imposter.service\n"
_VERSION_ONE = f"1:name=systemd:{_CGROUP}/init.scope\n"


@pytest.mark.parametrize(
    "fault",
    [
        {"parent": 2},
        {"session": 99},
        {"cgroup": _ELSEWHERE},
        {"cgroup": _VERSION_ONE},
    ],
    ids=["parent", "session", "cgroup", "cgroup version 1"],
)
def test_a_rejected_manager_takes_the_helper_with_it(
    procfs: Path, fault: dict[str, object]
) -> None:
    """Each wrong fact alone refuses both processes."""
    _rewrite(procfs / "100", **fault)

    assert _reported(procfs, _answer) == _incomplete(100, 101), fault


@pytest.mark.parametrize(
    "fault",
    [
        {"comm": "sd-pam"},
        {"parent": 1},
        {"session": 101},
        {"cgroup": _ELSEWHERE},
    ],
    ids=["name", "parent", "session", "cgroup"],
)
def test_a_rejected_helper_leaves_the_manager_recognized(
    procfs: Path, fault: dict[str, object]
) -> None:
    """Each wrong fact alone refuses the helper."""
    _rewrite(procfs / "101", **fault)

    assert _reported(procfs, _answer) == _incomplete(101), fault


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

    def replaced(uid: int) -> users_manager.UserManager:
        """Let another process take the PID between the probes and now."""
        _rewrite(procfs / str(pid), started=900)
        return _answer(uid)

    assert _reported(procfs, replaced) == _incomplete(*left), "not the same"


def test_a_process_replaced_while_it_is_read_is_not_trusted(
    procfs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control group must belong to the instance that was identified."""
    read = Path.read_bytes

    def read_then_replace(path: Path) -> bytes:
        """Replace the manager as soon as its control group has been read."""
        content = read(path)
        if path.parts[-2:] == ("100", "cgroup"):
            _rewrite(path.parent, started=900)
        return content

    monkeypatch.setattr(Path, "read_bytes", read_then_replace)

    assert _reported(procfs, _answer) == _incomplete(100, 101), "replaced"


def test_two_helpers_are_both_refused(procfs: Path) -> None:
    """A second candidate leaves the operator to tell them apart."""
    add_process(procfs, 102, _HELPER)
    DeniedTable.denied |= {"102"}

    assert _reported(procfs, _answer) == _incomplete(101, 102), "ambiguous"


@pytest.mark.parametrize(
    ("name", "content"),
    [("stat", None), ("cgroup", None), ("cgroup", _ELSEWHERE)],
    ids=["stat unreadable", "cgroup unreadable", "another cgroup"],
)
def test_a_doubtful_real_helper_does_not_leave_a_false_one(
    procfs: Path, name: str, content: str | None
) -> None:
    """A candidate that cannot be confirmed still counts against the others."""
    add_process(procfs, 102, _HELPER)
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

    def exited(uid: int) -> users_manager.UserManager:
        """Let the process with no identity exit before recognition."""
        shutil.rmtree(gone)
        return _answer(uid)

    assert _reported(procfs, exited) == [], "both still recognized"


@pytest.mark.parametrize(
    "manager",
    [
        pytest.param(lambda _: "query_failed", id="no answer"),
        pytest.param(
            lambda _: users_manager.UserManager(999, _CGROUP), id="another PID"
        ),
    ],
)
def test_without_an_answer_nothing_changes(
    procfs: Path,
    manager: typ.Callable[[int], users_manager.UserManager | users_manager.Miss],
) -> None:
    """Neither process is passed over."""
    assert _reported(procfs, manager) == _incomplete(100, 101), "as before"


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
    add_process(procfs, 102, _HELPER)
    DeniedTable.denied |= {"102"}

    assert _reported(procfs, _answer) == [], "the accepted limit"
    (procfs / "102" / "maps").write_text(
        "0-1 r--p 0 00:2a 7 /task/file\n", encoding="utf-8"
    )
    assert _reported(procfs, _answer, identities={(os.makedev(0, 42), 7)}) == [
        Blocker(BlockerKind.PROCESS, "102")
    ], "what can be seen of it still blocks"


@pytest.mark.parametrize(
    ("fault", "outcome"),
    [
        (None, "recognized"),
        ("100", "manager_unconfirmed"),
        ("101", "helper_unconfirmed"),
    ],
)
def test_each_inspection_that_asks_records_one_outcome(
    procfs: Path,
    fault: str | None,
    outcome: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The record names a fixed category and nothing about any process."""
    if fault is not None:
        _rewrite(procfs / fault, session=99)
    caplog.set_level(logging.INFO, logger="git_donkey.scratch_observability")

    _reported(procfs, _answer)

    assert _outcomes(caplog) == [("scratch_user_manager", outcome)], caplog.text
    assert str(procfs) not in caplog.text, "no path is logged"


@pytest.mark.parametrize("miss", ["no_systemctl", "query_failed", "answer_unusable"])
def test_a_missing_answer_is_recorded_and_changes_nothing(
    procfs: Path, miss: users_manager.Miss, caplog: pytest.LogCaptureFixture
) -> None:
    """Why there is no answer is recorded; both processes are still reported."""
    caplog.set_level(logging.INFO, logger="git_donkey.scratch_observability")

    assert _reported(procfs, lambda _: miss) == _incomplete(100, 101), miss
    assert _outcomes(caplog) == [("scratch_user_manager", miss)], caplog.text


def test_nothing_is_recorded_without_a_question(
    procfs: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """An inspection with no gap asks nothing and records nothing."""
    DeniedTable.denied = set()
    caplog.set_level(logging.INFO, logger="git_donkey.scratch_observability")

    _reported(procfs, _answer)

    assert _outcomes(caplog) == [], caplog.text


def _outcomes(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """Return the operation and result of each record."""
    return [
        (record.__dict__["operation"], record.__dict__["result"])
        for record in caplog.records
    ]


def test_systemd_elsewhere_is_still_a_gap(procfs: Path) -> None:
    """Running ``systemd --user`` in the group does not make it the manager."""
    add_process(procfs, 200, Process("systemd", parent=1, session=200, started=900))
    DeniedTable.denied |= {"200"}

    assert _reported(procfs, _answer) == _incomplete(200), "not the MainPID"


@pytest.mark.parametrize("pid", [100, 101])
def test_a_recognized_process_using_the_task_blocks(procfs: Path, pid: int) -> None:
    """Only the denial is passed over; what can be read is checked."""
    proc = procfs / str(pid)
    (proc / "maps").write_text("0-1 r--p 0 00:2a 7 /task/file\n", encoding="utf-8")

    assert _reported(procfs, _answer, identities={(os.makedev(0, 42), 7)}) == [
        Blocker(BlockerKind.PROCESS, str(pid))
    ], "a mapped task file must still block"


@pytest.mark.parametrize("pid", [100, 101])
def test_an_undecided_long_path_is_still_reported(procfs: Path, pid: int) -> None:
    """The exemption covers a denial, not a path that identity cannot place."""
    DeniedTable.too_long = {str(pid)}
    device = (procfs / str(pid) / "cwd").stat().st_dev

    assert _reported(procfs, _answer, identities={(device, -1)}) == _incomplete(pid), (
        "the long path must be reported"
    )


def test_the_question_is_asked_once_each_time_and_only_for_a_gap(
    procfs: Path,
) -> None:
    """Nothing is kept from one inspection to the next."""
    asked: list[int] = []

    def counting(uid: int) -> users_manager.UserManager:
        """Note each question."""
        asked.append(uid)
        return _answer(uid)

    _reported(procfs, counting)
    _reported(procfs, counting)
    assert asked == [_UID, _UID], "once for each inspection"
    DeniedTable.denied = set()
    _reported(procfs, counting)
    assert asked == [_UID, _UID], "not without a gap"


def _systemctl(directory: Path, body: str) -> Path:
    """Install a stand-in ``systemctl`` that runs ``body``."""
    script = directory / "systemctl"
    script.write_text(f"#!{sys.executable} -I\n{body}\n", encoding="utf-8")
    script.chmod(0o700)
    return script


_GOOD = {
    "MainPID": "100",
    "ControlGroup": _CGROUP,
    "ActiveState": "active",
}


def _printing(properties: dict[str, str], *extra: str) -> str:
    """Print the properties as ``systemctl show`` does."""
    lines = [f"{name}={value}" for name, value in properties.items()]
    return f"print({chr(10).join([*lines, *extra])!r})"


def _query(
    script: Path, timeout: float = 30
) -> users_manager.UserManager | users_manager.Miss:
    """Ask through the stand-in."""
    return users_manager.query_user_manager(_UID, candidates=[script], timeout=timeout)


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
            _printing(_GOOD | {"ControlGroup": "/user.slice/user@0.service"}),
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


def test_this_host_s_user_manager_needs_no_review(tmp_path: Path) -> None:
    """Against the real ``/proc``, neither process is left to the operator."""
    manager = users_manager.query_user_manager(_UID)
    if isinstance(manager, str):
        pytest.skip(f"no user manager here: {manager}")
    scope = processes.Scope(_UID)
    before = list(processes.users(tmp_path, set(), Path("/proc"), scope))
    if Blocker(BlockerKind.INCOMPLETE, str(manager.pid)) not in before:
        pytest.skip("the user manager can be read here")
    helpers = {
        str(path.name)
        for path in Path("/proc").iterdir()
        if path.name.isdecimal()
        and (facts := users_manager.process(path)) is not None
        and (facts.comm, facts.parent) == (_PAM, manager.pid)
    }
    scope = processes.Scope(_UID, manager=users_manager.query_user_manager)

    after = list(processes.users(tmp_path, set(), Path("/proc"), scope))

    pids = {blocker.reference for blocker in after}
    assert not pids & {str(manager.pid), *helpers}, after
