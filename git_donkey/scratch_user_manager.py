"""Recognize the account's systemd user manager and its PAM helper.

Both run as the user, yet the kernel denies much of their ``/proc`` entries, so
every inspection would ask the operator to review them. Recognition names the
processes whose *denied* probes may be passed over, in three steps: ``choose``
takes the candidates from facts already read, ``confirm_in_proc`` reads
``/proc`` again to confirm them, and ``assess`` states what follows.
``recognize`` puts the question and runs the steps. Recognition rests on
facts that a process of the same user cannot set: the main process ID that the system
manager reports for ``user@UID.service``, and session membership, which is only
inherited. A process name and a control group prove nothing alone.

Nothing is cached: each inspection asks again. The outcome is one of a fixed
set, so that an operator can see why nothing was passed over.
"""

import collections.abc as cabc
import dataclasses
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


@dataclasses.dataclass(frozen=True, slots=True)
class Choice:
    """Hold what the listed facts put forward, before any of it is confirmed.

    Attributes
    ----------
    manager : Path or None
        The process with the reported PID, a parent of 1 and its own session.
    helpers : tuple of Path
        Every process with the helper's name, parent and session.
    unidentified : tuple of Path
        Every process whose facts could not be read.
    """

    manager: Path | None
    helpers: tuple[Path, ...]
    unidentified: tuple[Path, ...]


@dataclasses.dataclass(frozen=True, slots=True)
class Confirmed:
    """Hold the chosen processes that ``/proc`` went on to confirm.

    Attributes
    ----------
    manager : Path or None
        The user manager.
    helper : Path or None
        Its PAM helper, never set without the manager.
    """

    manager: Path | None = None
    helper: Path | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class ManagerPort:
    """Ask for the account's user manager, and report what came of asking.

    Attributes
    ----------
    ask : callable
        Return the manager of an account, or why there is no usable answer.
    record : callable
        Receive the outcome of each time the question is asked.
    """

    ask: cabc.Callable[[int], UserManager | Miss]
    record: cabc.Callable[[Recognition], None]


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
        None for an ``OSError``, such as a process that has gone or a denial,
        and for a line that does not parse (``ValueError``, ``IndexError``).
        None is the cautious answer: such a process is never recognized, and
        while it exists no helper is.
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


def _is_manager(path: Path, facts: Process | None, pid: int) -> bool:
    """Tell whether a listed process is the one the answer names."""
    if facts is None or path.name != str(pid):
        return False
    return (facts.parent, facts.session) == (1, pid)


def _claims_to_help(facts: Process | None, manager_pid: int) -> bool:
    """Tell whether a process has the helper's name, parent and session."""
    if facts is None:
        return False
    found = (facts.comm, facts.parent, facts.session)
    return found == (_PAM_HELPER, manager_pid, manager_pid)


def choose(listed: cabc.Mapping[Path, Process | None], manager: UserManager) -> Choice:
    """Choose the candidates from the listed facts and the answer.

    Nothing is read: the facts were read before the processes were probed.

    Parameters
    ----------
    listed : mapping of Path to Process or None
        Each of the account's processes, with the facts read for it.
    manager : UserManager
        The system manager's answer, asked after the probes.

    Returns
    -------
    Choice
        The manager, the helper's claimants and the unidentified processes.
    """
    pid = manager.pid
    return Choice(
        next((path for path in listed if _is_manager(path, listed[path], pid)), None),
        tuple(path for path in listed if _claims_to_help(listed[path], pid)),
        tuple(path for path in listed if listed[path] is None),
    )


def _is_member(path: Path, listed: Process | None, cgroup: str) -> bool:
    """Read ``/proc`` to check the process is in the group and still the same.

    An ``OSError`` from reading ``cgroup``, and an identity that ``process``
    cannot read, give False. False is the cautious answer: the process is not
    recognized, so its denied probes are left for review.

    Returns
    -------
    bool
        Whether the instance that was listed is in the unit's group.
    """
    try:
        groups = (path / "cgroup").read_bytes().decode(errors="replace")
    except OSError:
        return False
    if f"0::{cgroup}/init.scope" not in groups.splitlines():
        return False
    # Read the identity again: the group belongs to the instance that was probed.
    return process(path) == listed


def _confirm_helper(
    listed: cabc.Mapping[Path, Process | None], choice: Choice, cgroup: str
) -> Path | None:
    """Read ``/proc``: find the one helper, or none if there is any doubt."""
    # A live process that cannot be identified might be the real helper, and a
    # claimant that fails confirmation still casts doubt on the others.
    if any(path.exists() for path in choice.unidentified) or len(choice.helpers) != 1:
        return None
    path = choice.helpers[0]
    return path if _is_member(path, listed[path], cgroup) else None


def confirm_in_proc(
    listed: cabc.Mapping[Path, Process | None], choice: Choice, cgroup: str
) -> Confirmed:
    """Read ``/proc`` again to confirm what was chosen.

    This is the last step: it reads each candidate's control group and identity,
    and asks whether an unidentified process still exists.

    Parameters
    ----------
    listed : mapping of Path to Process or None
        The facts read before the processes were probed.
    choice : Choice
        The candidates taken from those facts.
    cgroup : str
        Control group of the manager's unit.

    Returns
    -------
    Confirmed
        Empty unless the manager is confirmed. The helper is included only
        when exactly one process claims to be it, that one is confirmed, and no
        live process is unidentified.
    """
    main = choice.manager
    if main is None or not _is_member(main, listed[main], cgroup):
        return Confirmed()
    return Confirmed(main, _confirm_helper(listed, choice, cgroup))


def assess(confirmed: Confirmed) -> tuple[frozenset[Path], Recognition]:
    """Name what may be passed over, and the outcome.

    Parameters
    ----------
    confirmed : Confirmed
        What ``/proc`` confirmed.

    Returns
    -------
    tuple of frozenset of Path and str
        The processes whose denied probes may be passed over, and the outcome.
    """
    if confirmed.manager is None:
        return frozenset(), "manager_unconfirmed"
    if confirmed.helper is None:
        return frozenset([confirmed.manager]), "helper_unconfirmed"
    return frozenset([confirmed.manager, confirmed.helper]), "recognized"


def recognize(
    listed: cabc.Mapping[Path, Process | None], uid: int, port: ManagerPort
) -> frozenset[Path]:
    """Ask for the user manager, confirm the answer and record the outcome.

    This has effects: it asks through ``port``, reads ``/proc`` again and
    records the outcome through ``port``.

    Parameters
    ----------
    listed : mapping of Path to Process or None
        Each of the account's processes, identified before it was probed.
    uid : int
        Account whose user manager is asked for.
    port : ManagerPort
        The question, and the recorder of its outcome.

    Returns
    -------
    frozenset of Path
        The processes whose denied probes may be passed over.
    """
    answer = port.ask(uid)
    if isinstance(answer, str):
        port.record(answer)
        return frozenset()
    choice = choose(listed, answer)
    found, outcome = assess(confirm_in_proc(listed, choice, answer.cgroup))
    port.record(outcome)
    return found
