"""Read what recognition of the systemd user manager needs from the host.

``query_user_manager`` asks ``systemctl`` which process is the account's user
manager, ``process`` reads one process's identity, and ``reread`` looks at one
again. ``scratch_recognition`` decides what follows from them.
"""

import collections.abc as cabc
import subprocess  # ruff: ignore[suspicious-subprocess-import] - asks systemctl
from pathlib import Path

from git_donkey.scratch_recognition import Miss, Process, Reading, UserManager

# Fixed locations: a ``PATH`` lookup would let any process of the account
# answer by planting a ``systemctl``.
_SYSTEMCTL = (Path("/usr/bin/systemctl"), Path("/bin/systemctl"))
_TIMEOUT = 5.0
_PROPERTIES = ("MainPID", "ControlGroup", "ActiveState")
# Linux caps a PID at seven digits; ``int`` itself refuses some longer strings.
_PID_DIGITS = 10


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


def reread(procfs: Path, pid: int, cgroup: str) -> Reading:
    """Look at one process again: existence, unit membership and identity.

    The process is in the unit when one whole line of its ``cgroup`` file names
    the unit's ``init.scope`` in the unified hierarchy. The file is read before
    the identity, so that an unchanged identity shows that the membership
    belongs to the instance that was probed. An ``OSError`` from reading
    ``cgroup`` gives no membership, and ``process`` gives
    None for an identity that cannot be read. Both are the cautious answer: the
    process is not recognized, so its denied probes are left for review.

    Parameters
    ----------
    procfs : Path
        Linux process filesystem.
    pid : int
        Process to look at.
    cgroup : str
        Control group of the manager's unit.

    Returns
    -------
    Reading
        What this look showed.
    """
    proc = procfs / str(pid)
    try:
        groups = (proc / "cgroup").read_bytes().decode(errors="replace")
    except OSError:
        groups = ""
    in_unit = f"0::{cgroup}/init.scope" in groups.splitlines()
    return Reading(proc.exists(), process(proc), in_unit)
