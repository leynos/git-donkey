"""Recognize the account's systemd user manager and its PAM helper.

Both run as the user, yet the kernel denies much of their ``/proc`` entries, so
every inspection would ask the operator to review them. ``recognized`` names
the processes whose *denied* probes may be passed over. It rests on facts that
a process of the same user cannot set: the main process ID that the system
manager reports for ``user@UID.service``, and session membership, which is only
inherited. A process name and a control group prove nothing alone.

Nothing is cached: each inspection asks again.
"""

import collections.abc as cabc
import dataclasses
import subprocess  # ruff: ignore[suspicious-subprocess-import] - asks systemctl
from pathlib import Path

# Fixed locations: a ``PATH`` lookup would let any process of the account
# answer by planting a ``systemctl``.
_SYSTEMCTL = (Path("/usr/bin/systemctl"), Path("/bin/systemctl"))
_TIMEOUT = 5.0
_PROPERTIES = ("MainPID", "ControlGroup", "ActiveState")
_PAM_HELPER = "(sd-pam)"
# Linux caps a PID at seven digits; ``int`` itself refuses some longer strings.
_PID_DIGITS = 10


@dataclasses.dataclass(frozen=True, slots=True)
class UserManager:
    """Identify one account's user manager as the system manager reports it.

    Attributes
    ----------
    pid : int
        Main process of ``user@UID.service``.
    cgroup : str
        Control group of the unit, from the root of the unified hierarchy.
    """

    pid: int
    cgroup: str


@dataclasses.dataclass(frozen=True, slots=True)
class Process:
    """Bind the facts read from one ``stat`` line to one process instance."""

    comm: str
    parent: int
    session: int
    started: int


def _answer(text: str, uid: int) -> UserManager | None:
    """Accept each property once, well formed, for an active unit."""
    found: dict[str, list[str]] = {name: [] for name in _PROPERTIES}
    for line in text.splitlines():
        name, separator, value = line.partition("=")
        if separator and name in found:
            found[name].append(value)
    if any(len(values) != 1 for values in found.values()):
        return None
    pid, cgroup, state = (found[name][0] for name in _PROPERTIES)
    digits = pid.isascii() and pid.isdecimal() and len(pid) <= _PID_DIGITS
    if not (digits and int(pid) > 1):
        return None
    ours = cgroup.startswith("/") and cgroup.endswith(f"/user@{uid}.service")
    return UserManager(int(pid), cgroup) if ours and state == "active" else None


def query_user_manager(
    uid: int,
    *,
    candidates: cabc.Sequence[Path] = _SYSTEMCTL,
    timeout: float = _TIMEOUT,
) -> UserManager | None:
    """Ask the system manager for the account's user manager.

    ``systemctl`` runs with an environment built here, so that no inherited
    bus address or ``SYSTEMD_*`` setting can redirect the question.

    Parameters
    ----------
    uid : int
        Account whose ``user@UID.service`` is asked for.
    candidates : sequence of Path, optional
        Places to look for ``systemctl``; the first that exists is run.
    timeout : float, optional
        Seconds to wait for an answer.

    Returns
    -------
    UserManager or None
        None when there is no trustworthy answer, for any reason.
    """
    systemctl = next((path for path in candidates if path.is_file()), None)
    if systemctl is None:
        return None
    command = [str(systemctl), "--system", "--no-pager", "show"]
    command.append(f"user@{uid}.service")
    command.extend(f"--property={name}" for name in _PROPERTIES)
    try:
        completed = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
            command,
            env={"LC_ALL": "C"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
        )
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None
    return _answer(completed.stdout, uid)


def process(proc: Path) -> Process | None:
    """Read one process's identity, or None if it cannot be read.

    Parameters
    ----------
    proc : Path
        The process's directory in the process filesystem.

    Returns
    -------
    Process or None
        Name, parent, session and start time from a single read of ``stat``.
    """
    try:
        line = (proc / "stat").read_bytes().decode(errors="replace")
        # The name is bracketed and may itself hold brackets and spaces.
        head, _, tail = line.rpartition(")")
        fields = tail.split()
        return Process(
            head.partition("(")[2], int(fields[1]), int(fields[3]), int(fields[19])
        )
    except (OSError, ValueError, IndexError):
        return None


def _member(proc: Path, listed: Process | None, cgroup: str) -> Process | None:
    """Return the listed process if it is in the group and still the same."""
    if listed is None:
        return None
    try:
        groups = (proc / "cgroup").read_bytes().decode(errors="replace")
    except OSError:
        return None
    # Read the identity again: the group belongs to the instance that was probed.
    if f"0::{cgroup}/init.scope" not in groups.splitlines():
        return None
    return listed if process(proc) == listed else None


def recognized(
    listed: cabc.Mapping[Path, Process | None], manager: UserManager | None
) -> frozenset[Path]:
    """Name the user manager and PAM helper among the listed processes.

    Parameters
    ----------
    listed : mapping of Path to Process or None
        Each of the account's processes, identified before it was probed.
    manager : UserManager or None
        The system manager's answer, asked after the probes.

    Returns
    -------
    frozenset of Path
        Empty unless the manager is recognized. The helper is included only
        when exactly one process qualifies as one.
    """
    if manager is None:
        return frozenset()
    main = next((path for path in listed if path.name == str(manager.pid)), None)
    if main is None:
        return frozenset()
    facts = _member(main, listed[main], manager.cgroup)
    if facts is None or (facts.parent, facts.session) != (1, manager.pid):
        return frozenset()
    helpers = [
        path
        for path, identity in listed.items()
        if identity is not None
        and (identity.comm, identity.parent, identity.session)
        == (_PAM_HELPER, manager.pid, manager.pid)
        and _member(path, identity, manager.cgroup) is not None
    ]
    return frozenset([main, *helpers] if len(helpers) == 1 else [main])
