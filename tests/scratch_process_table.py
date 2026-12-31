"""Prepare process tables that stand in for ``/proc`` in scratch tests.

The user manager is PID 100 and its helper PID 101, both in the manager unit's
control group, and every probe of either that the kernel would deny is denied.
"""

import errno
import os
import typing as typ
from pathlib import Path

from git_donkey.scratch_recognition import Process, UserManager

UID = os.getuid()
CGROUP = f"/user.slice/user-{UID}.slice/user@{UID}.service"
MANAGER = UserManager(100, CGROUP)
PAM = "(sd-pam)"
SYSTEMD = Process("systemd", parent=1, session=100, started=500)
HELPER = Process(PAM, parent=100, session=100, started=500)


class DeniedTable(Path):
    """Deny what the kernel denies, or what a case asks for."""

    denied: typ.ClassVar[set[str]] = {"100", "101"}
    too_long: typ.ClassVar[set[str]] = set()

    @typ.override
    def readlink(self) -> typ.Self:
        """Refuse the links of the denied processes."""
        holder = self.parent.parent if self.parent.name == "fd" else self.parent
        pid = holder.name
        if self.name == "cwd" and pid in self.too_long:
            raise OSError(errno.ENAMETOOLONG, "File name too long")
        if pid in self.denied:
            raise PermissionError
        return super().readlink()


def write_stat(proc: Path, facts: Process) -> None:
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
    (proc / "cgroup").write_text(f"0::{CGROUP}/init.scope\n", encoding="utf-8")
    write_stat(proc, facts)
    return proc
