"""Recognize the account's systemd user manager and its PAM helper.

Both run as the user, yet the kernel denies much of their ``/proc`` entries, so
every inspection would ask the operator to review them. ``recognized`` names
the processes whose *denied* probes may be passed over. It rests on facts that
a process of the same user cannot set: the main process ID that the system
manager reports for ``user@UID.service``, and session membership, which is only
inherited. A process name and a control group prove nothing alone.

Nothing is cached: each inspection asks again. ``assess`` also names the
outcome, from a fixed set, so that an operator can see why nothing was passed
over.
"""

import collections.abc as cabc
import dataclasses
import itertools
import subprocess  # ruff: ignore[suspicious-subprocess-import] - asks systemctl
import typing as typ
from pathlib import Path

# Fixed locations: a ``PATH`` lookup would let any process of the account
# answer by planting a ``systemctl``.
_SYSTEMCTL = (Path("/usr/bin/systemctl"), Path("/bin/systemctl"))
_TIMEOUT = 5.0
_PROPERTIES = ("MainPID", "ControlGroup", "ActiveState")
_PAM_HELPER = "(sd-pam)"
# Linux caps a PID at seven digits; ``int`` itself refuses some longer strings.
_PID_DIGITS = 10

type Miss = typ.Literal["no_systemctl", "query_failed", "answer_unusable"]
"""Why ``systemctl`` gave no answer that can be used."""

type Recognition = (
    Miss | typ.Literal["recognized", "manager_unconfirmed", "helper_unconfirmed"]
)
"""The outcome of one inspection that asked for the user manager."""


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


def _properties(text: str) -> dict[str, str] | None:
    """Collect the wanted properties, or None unless each occurs once."""
    found: dict[str, list[str]] = {name: [] for name in _PROPERTIES}
    for line in text.splitlines():
        name, separator, value = line.partition("=")
        if separator and name in found:
            found[name].append(value)
    if any(len(values) != 1 for values in found.values()):
        return None
    return {name: values[0] for name, values in found.items()}


def _main_pid(value: str) -> int | None:
    """Read a PID above 1 written in ASCII decimal."""
    digits = value.isascii() and value.isdecimal()
    short = len(value) <= _PID_DIGITS
    pid = int(value) if digits and short else 0
    return pid if pid > 1 else None


def _is_unit_group(cgroup: str, uid: int) -> bool:
    """Tell whether a control group path ends at the account's manager unit."""
    return cgroup.startswith("/") and cgroup.endswith(f"/user@{uid}.service")


def _answer(text: str, uid: int) -> UserManager | None:
    """Accept each property once, well formed, for an active unit."""
    found = _properties(text)
    if found is None or found["ActiveState"] != "active":
        return None
    pid, cgroup = _main_pid(found["MainPID"]), found["ControlGroup"]
    if pid is None or not _is_unit_group(cgroup, uid):
        return None
    return UserManager(pid, cgroup)


def query_user_manager(
    uid: int,
    *,
    candidates: cabc.Sequence[Path] = _SYSTEMCTL,
    timeout: float = _TIMEOUT,
) -> UserManager | Miss:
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
    UserManager or str
        The manager, or why there is no trustworthy answer.
    """
    systemctl = next((path for path in candidates if path.is_file()), None)
    if systemctl is None:
        return "no_systemctl"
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
        return "query_failed"
    return _answer(completed.stdout, uid) or "answer_unusable"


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


def _manager(
    listed: cabc.Mapping[Path, Process | None], manager: UserManager
) -> Path | None:
    """Find the listed process that is the manager the answer names."""
    main = next((path for path in listed if path.name == str(manager.pid)), None)
    if main is None:
        return None
    facts = _member(main, listed[main], manager.cgroup)
    if facts is None or (facts.parent, facts.session) != (1, manager.pid):
        return None
    return main


def _is_unidentified(path: Path, identity: Process | None) -> bool:
    """Tell whether a live process could not be identified."""
    return identity is None and path.exists()


def _claims_to_help(identity: Process | None, manager_pid: int) -> bool:
    """Tell whether a process has the helper's name, parent and session."""
    if identity is None:
        return False
    found = (identity.comm, identity.parent, identity.session)
    return found == (_PAM_HELPER, manager_pid, manager_pid)


def _helper(
    listed: cabc.Mapping[Path, Process | None], manager: UserManager
) -> Path | None:
    """Find the one PAM helper, or none if there is any doubt about which."""
    # A live process that cannot be identified might be the real helper.
    if any(itertools.starmap(_is_unidentified, listed.items())):
        return None
    # Count before confirming: a candidate that fails still casts doubt.
    candidates = [path for path in listed if _claims_to_help(listed[path], manager.pid)]
    if len(candidates) != 1:
        return None
    path = candidates[0]
    return None if _member(path, listed[path], manager.cgroup) is None else path


def recognized(
    listed: cabc.Mapping[Path, Process | None], manager: UserManager
) -> frozenset[Path]:
    """Name the user manager and PAM helper among the listed processes.

    Parameters
    ----------
    listed : mapping of Path to Process or None
        Each of the account's processes, identified before it was probed.
    manager : UserManager
        The system manager's answer, asked after the probes.

    Returns
    -------
    frozenset of Path
        Empty unless the manager is recognized. The helper is included only
        when exactly one process has its name, parent and session, that one
        is confirmed, and no live process is unidentified.
    """
    main = _manager(listed, manager)
    if main is None:
        return frozenset()
    helper = _helper(listed, manager)
    return frozenset([main] if helper is None else [main, helper])


def assess(
    listed: cabc.Mapping[Path, Process | None], answer: UserManager | Miss
) -> tuple[frozenset[Path], Recognition]:
    """Recognize what the answer allows, and name the outcome.

    Parameters
    ----------
    listed : mapping of Path to Process or None
        Each of the account's processes, identified before it was probed.
    answer : UserManager or str
        The manager, or why ``systemctl`` gave no usable answer.

    Returns
    -------
    tuple of frozenset of Path and str
        The processes whose denied probes may be passed over, and the outcome.
    """
    if isinstance(answer, str):
        return frozenset(), answer
    found = recognized(listed, answer)
    # The helper is only ever found with the manager, so the count says which.
    outcomes = ("manager_unconfirmed", "helper_unconfirmed", "recognized")
    return found, outcomes[len(found)]
