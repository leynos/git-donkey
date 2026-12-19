"""Command-level policy shared by the report, observation, and run adapter.

The exit-status and verdict tables and the worktree warning policy describe what
a run's outcome means without rendering it. Keeping them here lets the
coordinator in :mod:`git_donkey.wheresat` and the recorder in
:mod:`git_donkey.wheresat_observation` read the same policy the report renders,
without either of them importing the presentation layer. Nothing here reads
Git or serialises output: the graph arrives through the
:class:`~git_donkey.wheresat_ports.WheresatGraph` port.
"""

from __future__ import annotations

import types
import typing as typ

from git_donkey.wheresat_errors import WheresatGraphError
from git_donkey.wheresat_records import (
    Established,
    Indeterminate,
    Unresolved,
    WorktreeState,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey.observability import WheresatVerdictLabel
    from git_donkey.wheresat_ports import WheresatGraph

EXIT_CODES: typ.Final[cabc.Mapping[type, int]] = types.MappingProxyType({
    Established: 0,
    Unresolved: 1,
    Indeterminate: 3,
})
"""Exit status per assessment.

``2`` is reserved for a usage, configuration, or write failure, which is
decided at the command-line boundary rather than by an assessment. A credential
the ladder needed is not one of those: it is caught where the forge is opened
and reported as an unanswered question, so the run that wanted GitHub and could
not reach it exits ``3``.
"""

EXIT_USAGE: typ.Final = 2
"""Exit status for a usage, configuration, or write failure with no assessment."""

VERDICT_WORDS: typ.Final[cabc.Mapping[type, WheresatVerdictLabel]] = (
    types.MappingProxyType({
        Established: "established",
        Unresolved: "unresolved",
        Indeterminate: "indeterminate",
    })
)
"""Verdict word per assessment, keyed as ``EXIT_CODES`` is.

``error`` is the fourth verdict and is not here, because it is not an
assessment: a run that never collected evidence reports it. The run itself
reads this table to label the observation it records, so the word a report
prints and the word a recorder stores cannot drift apart — which is why the
words are typed as the label a
:class:`~git_donkey.observability.Observation` carries, rather than as bare
strings a reader would have to check by eye.
"""

ERROR_VERDICT: typ.Final[WheresatVerdictLabel] = "error"
"""The verdict a run that never reached an assessment reports.

Both the error envelope and the observation the run records on that path carry
it. Typed as the label rather than written where it is used, so the wire value
and the vocabulary a recorder stores cannot drift apart: dropping ``error``
from :data:`~git_donkey.observability.WheresatVerdictLabel` would fail the
typecheck here rather than ship a verdict no consumer knows.
"""


def worktree_warnings(branch: str, state: WorktreeState) -> tuple[str, ...]:
    """Return what a run warns about the worktree holding the child branch.

    A refusal to *run* the replay is not a refusal to *report* one: the command
    is safe to run with a stopped rebase or a dirty tree, and the command it
    prints is not, so the two states are reported as warnings and change
    neither the verdict nor the exit status.

    Parameters
    ----------
    branch : str
        Child branch the run read.
    state : WorktreeState
        What the worktree holding it is in the middle of.

    Returns
    -------
    tuple[str, ...]
        One warning per obstacle, in the order the worktree can be repaired:
        the operation first, then the changes that would also stop a replay.

    """
    warnings: list[str] = []
    if state.operation is not None:
        warnings.append(
            f"a {state.operation.value} is already in progress in the worktree "
            f"holding {branch}, so no replay can run there until it is finished "
            "or aborted"
        )
    if state.dirty:
        warnings.append(
            f"the worktree holding {branch} has uncommitted changes, so no "
            "replay can run there until they are committed or stashed"
        )
    return tuple(warnings)


def unknown_worktree_warning(branch: str, reason: str) -> tuple[str, ...]:
    """Return the warning a run that could not read the worktree reports.

    The state of a worktree is not evidence about a boundary, so failing to
    read it cannot make a verdict wrong and does not make the run
    indeterminate. It is reported instead of being dropped, because a run that
    warns about nothing is read as a run with nothing to warn about.

    Parameters
    ----------
    branch : str
        Child branch the run read.
    reason : str
        What Git reported.

    Returns
    -------
    tuple[str, ...]
        The warning, naming the reason the question went unanswered.

    """
    message = (
        f"the worktree holding {branch} could not be read, so whether a replay "
        f"can run there is not known: {reason}"
    )
    return (message,)


def warnings_for_worktree(graph: WheresatGraph, branch: str) -> tuple[str, ...]:
    """Return what the run warns about the worktree holding ``branch``.

    The replay command the report prints is safe to read and unsafe to run over
    uncommitted changes or a stopped operation, so the answer is rendered as a
    warning on every verdict and changes neither the verdict nor the exit
    status. A state Git could not report is warned about rather than dropped:
    the state is not evidence about a boundary, so it cannot make the run
    indeterminate, but a run that warned about nothing would be read as a run
    with nothing to warn about.

    Parameters
    ----------
    graph : WheresatGraph
        Read port the worktree state is asked through.
    branch : str
        Child branch the run read.

    Returns
    -------
    tuple[str, ...]
        One warning per obstacle, or the warning naming the reason the worktree
        could not be read.

    """
    try:
        state = graph.worktree_state(branch)
    except WheresatGraphError as exc:
        return unknown_worktree_warning(branch, str(exc))
    return worktree_warnings(branch, state)
