"""The patch identities gate 7 compares, and the prefixes it scans.

Gate 7 asks two kinds of question about a replay range. The whole range is
compared with the patch the parent landed, and — because a range can inherit
that work beside its own — every *prefix* of the range is compared too. Both
are diffs fed to ``git patch-id``, the most expensive question a run puts, so
they are collected here rather than beside the cheap graph reads, and only when
gate 7 can apply.

The prefix scan is bounded by the run's own ``--heuristic-window``: a prefix
costs a diff and an identifier, and a range past the window is left unscanned.
An unscanned range is recorded by absence, which the gate reads as
indeterminate — a question never put is not a negative answer.
"""

from __future__ import annotations

import dataclasses
import functools
import typing as typ

from git_donkey.wheresat_collect import ask
from git_donkey.wheresat_records import range_key

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey.wheresat_collect import CollectionContext


@dataclasses.dataclass(frozen=True, slots=True)
class _PatchAnswers:
    """The cumulative patch identifiers read, and those that could not be read."""

    identifiers: cabc.Mapping[str, str | None]
    landed: str | None
    faults: tuple[str, ...] = ()
    prefixes: cabc.Mapping[str, tuple[str | None, ...]] = dataclasses.field(
        default_factory=dict
    )


def _patch_answers(
    context: CollectionContext,
    *,
    landed: str | None,
    commits: tuple[str, ...],
) -> _PatchAnswers:
    """Return the cumulative patch identifiers gate 7 compares.

    The candidate's side is the cumulative change from the child's tip to the
    candidate, and the other side is the change the integration commit itself
    introduces against its first parent. Both are asked for only when gate 7
    can apply, because patch identification is the most expensive question the
    run can put.

    Returns
    -------
    _PatchAnswers
        The cumulative identifier per candidate commit, the identifier of the
        patch the integration commit introduces, and a reason for every
        identifier that could not be computed.

    """
    if landed is None:
        return _PatchAnswers(identifiers={}, landed=None)
    child_tip = context.request.child_tip
    identifiers: dict[str, str | None] = {}
    faults: list[str] = []
    for commit in commits:
        answer, fault = ask(
            f"cannot identify the cumulative patch {range_key(commit, child_tip)}",
            functools.partial(
                context.graph.cumulative_patch_identifier, commit, child_tip
            ),
        )
        if fault is not None:
            faults.append(fault.reason)
        else:
            identifiers[commit] = answer
    patch, fault = ask(
        f"cannot identify the patch {landed} introduces",
        functools.partial(
            context.graph.cumulative_patch_identifier, f"{landed}^", landed
        ),
    )
    if fault is not None:
        faults.append(fault.reason)
    prefixes, prefix_faults = _prefix_answers(
        context, identifiers=identifiers, child_tip=child_tip
    )
    faults.extend(prefix_faults)
    return _PatchAnswers(
        identifiers=identifiers,
        landed=patch,
        faults=tuple(faults),
        prefixes=prefixes,
    )


def _prefix_answers(
    context: CollectionContext,
    *,
    identifiers: cabc.Mapping[str, str | None],
    child_tip: str,
) -> tuple[cabc.Mapping[str, tuple[str | None, ...]], list[str]]:
    """Return each replay range's per-prefix patch identifiers, within the window.

    A prefix of the range is the range's first N commits, and its patch is the
    cumulative change those commits make. Asking every prefix is what catches a
    range that inherits the parent's landed work beside its own: no whole-range
    check sees it, but its first commit alone applies exactly what the parent
    landed.

    A range is scanned only while it is no longer than the run's own window,
    because a prefix is a diff and a patch identifier per position. A range past
    the window is left out of the mapping: an absent key is a question never
    put, which the gate reads as indeterminate rather than as a clear range.

    Returns
    -------
    tuple[collections.abc.Mapping[str, tuple[str | None, ...]], list[str]]
        The prefixes per range key and a reason for every range that could not
        be scanned.

    """
    horizon = context.request.heuristic_window
    answers: dict[str, tuple[str | None, ...]] = {}
    faults: list[str] = []
    for commit, identifier in identifiers.items():
        if identifier is None:
            continue
        scanned, reason = _scan_prefixes(context, commit, child_tip, horizon=horizon)
        if reason is not None:
            faults.append(reason)
        if scanned is not None:
            answers[range_key(commit, child_tip)] = scanned
    return answers, faults


def _scan_prefixes(
    context: CollectionContext,
    commit: str,
    child_tip: str,
    *,
    horizon: int,
) -> tuple[tuple[str | None, ...] | None, str | None]:
    """Return one range's per-prefix identifiers, or why it was not scanned.

    ``None`` with no reason is a range the commit list puts past the window: it
    was deliberately not scanned, so no key is recorded for it and the gate
    reads the range as unasked rather than as clear.

    Returns
    -------
    tuple[tuple[str | None, ...] | None, str | None]
        One identifier per prefix length, or no scan and the reason for it.

    """
    listed = _prefix_commits(context, commit, child_tip)
    if listed is None or len(listed) > horizon:
        return None, None
    asked: list[str | None] = []
    for position in range(1, len(listed) + 1):
        answer, fault = ask(
            f"cannot identify the cumulative patch of the first {position} "
            f"commit(s) of {range_key(commit, child_tip)}",
            functools.partial(
                context.graph.cumulative_patch_identifier, commit, listed[position - 1]
            ),
        )
        if fault is not None:
            return None, fault.reason
        asked.append(answer)
    return tuple(asked), None


def _prefix_commits(
    context: CollectionContext, commit: str, child_tip: str
) -> tuple[str, ...] | None:
    """Return the replay range's commits oldest first, or ``None`` if unlistable."""
    answer, fault = ask(
        f"cannot list the commits of {range_key(commit, child_tip)} for its prefixes",
        functools.partial(context.graph.commits_in_range, commit, child_tip),
    )
    if fault is not None:
        return None
    return tuple(answer or ())
