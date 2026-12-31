"""Recognize the account's systemd user manager and its PAM helper.

Both run as the user, yet the kernel denies much of their ``/proc`` entries, so
every inspection would ask the operator to review them. Recognition names the
processes whose *denied* probes may be passed over, in three steps: ``choose``
takes the candidates from facts already read, ``confirm`` looks at them again,
and ``assess`` states what follows. ``recognize`` puts the question and runs the
steps. Recognition rests on facts that a process of the same user cannot set:
the main process ID that the system manager reports for ``user@UID.service``,
and session membership, which is only inherited. A process name and a control
group prove nothing alone.

This is policy alone. Processes are known by PID, and what must be read is read
by the ``ask`` and ``reread`` ports that a caller supplies; see
``scratch_user_manager`` for the adapters. Nothing is kept: each inspection asks
again. The outcome is one of a fixed set, so that an operator can see why
nothing was passed over.
"""

import collections.abc as cabc
import dataclasses
import typing as typ

_PAM_HELPER = "(sd-pam)"

type Miss = typ.Literal["no_systemctl", "query_failed", "answer_unusable"]
"""Why the question gave no answer that can be used."""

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
    """Bind the facts that identify one process instance."""

    comm: str
    parent: int
    session: int
    started: int


@dataclasses.dataclass(frozen=True, slots=True)
class Reading:
    """Hold what a second look at one process showed.

    Attributes
    ----------
    alive : bool
        Whether the process still exists.
    identity : Process or None
        Its identity, read after its unit membership. None if unreadable.
    in_unit : bool
        Whether it is in the manager's unit scope. False if that is unknown.
    """

    alive: bool
    identity: Process | None = None
    in_unit: bool = False


type Ask = cabc.Callable[[int], UserManager | Miss]
"""Return the manager of an account, or why there is no usable answer."""

type Reread = cabc.Callable[[int, str], Reading]
"""Look at one process again, given its PID and the unit's control group."""


@dataclasses.dataclass(frozen=True, slots=True)
class Choice:
    """Hold what the listed facts put forward, before any of it is confirmed.

    Attributes
    ----------
    manager : int or None
        The process with the reported PID, a parent of 1 and its own session.
    helpers : tuple of int
        Every process with the helper's name, parent and session.
    unidentified : tuple of int
        Every process whose facts could not be read.
    """

    manager: int | None
    helpers: tuple[int, ...]
    unidentified: tuple[int, ...]


@dataclasses.dataclass(frozen=True, slots=True)
class Confirmed:
    """Hold the chosen processes that a second look went on to confirm.

    Attributes
    ----------
    manager : int or None
        The user manager.
    helper : int or None
        Its PAM helper, never set without the manager.
    """

    manager: int | None = None
    helper: int | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Recognized:
    """Say what may be passed over, and why.

    Attributes
    ----------
    exempt : frozenset of int
        The processes whose denied probes may be passed over.
    outcome : str
        The fixed name of what came of asking.
    """

    exempt: frozenset[int]
    outcome: Recognition


def _is_manager(pid: int, facts: Process | None, manager_pid: int) -> bool:
    """Tell whether a listed process is the one the answer names."""
    if facts is None or pid != manager_pid:
        return False
    return (facts.parent, facts.session) == (1, manager_pid)


def _claims_to_help(facts: Process | None, manager_pid: int) -> bool:
    """Tell whether a process has the helper's name, parent and session."""
    if facts is None:
        return False
    found = (facts.comm, facts.parent, facts.session)
    return found == (_PAM_HELPER, manager_pid, manager_pid)


def choose(listed: cabc.Mapping[int, Process | None], manager: UserManager) -> Choice:
    """Choose the candidates from the listed facts and the answer.

    Parameters
    ----------
    listed : mapping of int to Process or None
        Each of the account's processes by PID, with the facts read for it
        before it was probed.
    manager : UserManager
        The system manager's answer, asked after the probes.

    Returns
    -------
    Choice
        The manager, the helper's claimants and the unidentified processes.
    """
    named = manager.pid
    return Choice(
        next((pid for pid in listed if _is_manager(pid, listed[pid], named)), None),
        tuple(pid for pid in listed if _claims_to_help(listed[pid], named)),
        tuple(pid for pid in listed if listed[pid] is None),
    )


def _is_member(reading: Reading, listed: Process | None) -> bool:
    """Tell whether the process is in the unit and still the same instance."""
    # The identity is compared again: membership belongs to the probed instance.
    return reading.in_unit and reading.identity == listed


def _confirm_helper(
    listed: cabc.Mapping[int, Process | None],
    choice: Choice,
    cgroup: str,
    reread: Reread,
) -> int | None:
    """Find the one helper, or none if there is any doubt about which."""
    # A live process that cannot be identified might be the real helper, and a
    # claimant that fails confirmation still casts doubt on the others.
    doubtful = any(reread(pid, cgroup).alive for pid in choice.unidentified)
    if doubtful or len(choice.helpers) != 1:
        return None
    pid = choice.helpers[0]
    return pid if _is_member(reread(pid, cgroup), listed[pid]) else None


def confirm(
    listed: cabc.Mapping[int, Process | None],
    choice: Choice,
    cgroup: str,
    reread: Reread,
) -> Confirmed:
    """Look at the chosen processes again to confirm them.

    Parameters
    ----------
    listed : mapping of int to Process or None
        The facts read before the processes were probed.
    choice : Choice
        The candidates taken from those facts.
    cgroup : str
        Control group of the manager's unit.
    reread : callable
        Look at one process again.

    Returns
    -------
    Confirmed
        Empty unless the manager is confirmed. The helper is included only
        when exactly one process claims to be it, that one is confirmed, and no
        live process is unidentified.
    """
    main = choice.manager
    if main is None or not _is_member(reread(main, cgroup), listed[main]):
        return Confirmed()
    return Confirmed(main, _confirm_helper(listed, choice, cgroup, reread))


def assess(confirmed: Confirmed) -> Recognized:
    """Name what may be passed over, and the outcome.

    Parameters
    ----------
    confirmed : Confirmed
        What a second look confirmed.

    Returns
    -------
    Recognized
        The processes whose denied probes may be passed over, and the outcome.
    """
    if confirmed.manager is None:
        return Recognized(frozenset(), "manager_unconfirmed")
    if confirmed.helper is None:
        return Recognized(frozenset([confirmed.manager]), "helper_unconfirmed")
    return Recognized(frozenset([confirmed.manager, confirmed.helper]), "recognized")


def recognize(
    listed: cabc.Mapping[int, Process | None], uid: int, ask: Ask, reread: Reread
) -> Recognized:
    """Ask for the user manager and confirm the answer.

    Parameters
    ----------
    listed : mapping of int to Process or None
        Each of the account's processes by PID, identified before it was probed.
    uid : int
        Account whose user manager is asked for.
    ask : callable
        Put the question.
    reread : callable
        Look at one process again, after the answer.

    Returns
    -------
    Recognized
        What may be passed over, and the outcome for the caller to record.
    """
    answer = ask(uid)
    if isinstance(answer, str):
        return Recognized(frozenset(), answer)
    choice = choose(listed, answer)
    return assess(confirm(listed, choice, answer.cgroup, reread))
