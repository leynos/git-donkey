"""The patch identities gate 7 compares, and the prefixes it scans.

Gate 7 asks whether a replay range re-applies work the parent already landed.
The whole range is compared with the patch the parent landed, and — because a
range can inherit that work beside its own — every *prefix* of the range is
compared too. A patch identifier alone can miss a prefix that combines landed
work with child work, because the combined patch has a different identifier,
so each prefix's per-path changes are read as well; those are compared path by
path with the changes the landing makes. Both are diffs Git must compute, so
they are collected here rather than beside the cheap graph reads, and only when
gate 7 can apply.

The prefix scan is bounded by the run's own heuristic window: a prefix
costs a diff, an identifier and a raw diff, and a range past the window is left
unscanned. An unscanned range is recorded by absence, which the gate reads as
indeterminate — a question never put is not a negative answer.
"""

from __future__ import annotations

import dataclasses
import functools
import typing as typ

from git_donkey.wheresat_collect import ask
from git_donkey.wheresat_faults import Fault
from git_donkey.wheresat_records import EvidenceTier, range_key

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey.wheresat_collect import CollectionContext
    from git_donkey.wheresat_records import PathChange


@dataclasses.dataclass(frozen=True, slots=True)
class _PatchAnswers:
    """The patch and path answers read, and those that could not be read."""

    identifiers: cabc.Mapping[str, str | None]
    landed: str | None
    faults: tuple[Fault, ...] = ()
    prefixes: cabc.Mapping[str, tuple[str | None, ...]] = dataclasses.field(
        default_factory=dict
    )
    landed_changes: cabc.Mapping[str, PathChange] | None = None
    prefix_changes: cabc.Mapping[str, tuple[cabc.Mapping[str, PathChange], ...]] = (
        dataclasses.field(default_factory=dict)
    )


@dataclasses.dataclass(frozen=True, slots=True)
class _PrefixScan:
    """One range's scanned prefixes: identifiers and per-path changes.

    Both tuples hold one entry per prefix length, oldest first.
    """

    identifiers: tuple[str | None, ...]
    changes: tuple[cabc.Mapping[str, PathChange], ...]


def _patch_answers(
    context: CollectionContext,
    *,
    landed: str | None,
    commits: cabc.Sequence[tuple[str, EvidenceTier]],
) -> _PatchAnswers:
    """Return the cumulative patch identifiers gate 7 compares.

    The candidate's side is the cumulative change from the child's tip to the
    candidate, and the other side is the change the integration commit itself
    introduces against its first parent. Both are asked for only when gate 7
    can apply, because patch identification is the most expensive question the
    run can put. The per-path changes of the landing and of every prefix are
    asked alongside them, because a patch identifier alone cannot tell a mixed
    prefix from one that applies nothing the landing did.

    Parameters
    ----------
    context : CollectionContext
        The run's inputs, whose graph answers the patch questions.
    landed : str | None
        Integration commit the parent landed, or ``None`` when there is none.
    commits : collections.abc.Sequence[tuple[str, EvidenceTier]]
        Each candidate commit with the strongest evidence tier naming it.

    Returns
    -------
    _PatchAnswers
        The cumulative identifier per candidate commit, the identifier and path
        changes of the patch the integration commit introduces, the per-prefix
        answers, and a fault for every answer that could not be read. A fault
        on a candidate carries the tier that candidate could have established;
        a fault on the landing itself carries no tier and is therefore
        conservative.

    """
    if landed is None:
        return _PatchAnswers(identifiers={}, landed=None)
    child_tip = context.request.child_tip
    identifiers, candidate_faults = _candidate_identifiers(context, commits, child_tip)
    patch, landed_changes, landing_faults = _landing_answers(context, landed)
    prefixes, changes, prefix_faults = _prefix_answers(
        context,
        identifiers=identifiers,
        tier_by_commit=dict(commits),
        child_tip=child_tip,
    )
    return _PatchAnswers(
        identifiers=identifiers,
        landed=patch,
        faults=candidate_faults + landing_faults + tuple(prefix_faults),
        prefixes=prefixes,
        landed_changes=landed_changes,
        prefix_changes=changes,
    )


def _candidate_identifiers(
    context: CollectionContext,
    commits: cabc.Sequence[tuple[str, EvidenceTier]],
    child_tip: str,
) -> tuple[dict[str, str | None], tuple[Fault, ...]]:
    """Return each candidate's cumulative patch identifier and failed queries.

    A fault on a candidate carries the tier that candidate could have
    established, so an inferred candidate's failure cannot displace an attested
    boundary.

    Returns
    -------
    tuple[dict[str, str | None], tuple[Fault, ...]]
        The identifiers keyed by candidate commit, and the tiered faults for
        candidates whose cumulative patch could not be identified.
    """
    identifiers: dict[str, str | None] = {}
    faults: list[Fault] = []
    for commit, tier in commits:
        answer, fault = ask(
            f"cannot identify the cumulative patch {range_key(commit, child_tip)}",
            functools.partial(
                context.graph.cumulative_patch_identifier, commit, child_tip
            ),
        )
        if fault is not None:
            faults.append(dataclasses.replace(fault, tier=tier))
        else:
            identifiers[commit] = answer
    return identifiers, tuple(faults)


def _landing_answers(
    context: CollectionContext, landed: str
) -> tuple[str | None, cabc.Mapping[str, PathChange] | None, tuple[Fault, ...]]:
    """Return the landing's patch identifier and changes, with untiered faults.

    Returns
    -------
    tuple[
        str | None,
        collections.abc.Mapping[str, PathChange] | None,
        tuple[Fault, ...],
    ]
        The patch identifier, the changed paths, and the untiered faults for
        the landing queries that could not be answered.
    """
    patch, fault = ask(
        f"cannot identify the patch {landed} introduces",
        functools.partial(
            context.graph.cumulative_patch_identifier, f"{landed}^", landed
        ),
    )
    landed_changes, changes_fault = ask(
        f"cannot read the changes {landed} introduces",
        functools.partial(context.graph.changed_paths, f"{landed}^", landed),
    )
    faults = tuple(item for item in (fault, changes_fault) if item is not None)
    return patch, landed_changes, faults


def _prefix_answers(
    context: CollectionContext,
    *,
    identifiers: cabc.Mapping[str, str | None],
    tier_by_commit: cabc.Mapping[str, EvidenceTier],
    child_tip: str,
) -> tuple[
    cabc.Mapping[str, tuple[str | None, ...]],
    cabc.Mapping[str, tuple[cabc.Mapping[str, PathChange], ...]],
    list[Fault],
]:
    """Return each replay range's per-prefix patch and path answers, within the window.

    A prefix of the range is the range's first N commits, and its cumulative
    change is what those commits make together. Asking every prefix is what
    catches a range that inherits the parent's landed work beside its own: no
    whole-range check sees it, but its first commit alone applies exactly what
    the parent landed. The per-path changes are recorded beside the identifiers
    because a prefix that combines landed work with child work has a different
    patch identifier from the landing while still touching the paths it
    changed.

    A range is scanned only while it is no longer than the run's own window,
    because a prefix costs a diff, an identifier and a raw diff per position. A
    range past the window is left out of both mappings: an absent key is a
    question never put, which the gate reads as indeterminate rather than as a
    clear range.

    Returns
    -------
    tuple[
        collections.abc.Mapping[str, tuple[str | None, ...]],
        collections.abc.Mapping[
            str, tuple[collections.abc.Mapping[str, PathChange], ...]
        ],
        list[Fault],
    ]
        The prefix identifiers and per-path changes per range key, and a fault
        for every range that could not be scanned. Each fault carries the tier
        of the candidate whose scan failed.

    """
    horizon = context.request.heuristic_window
    answers: dict[str, tuple[str | None, ...]] = {}
    changes: dict[str, tuple[cabc.Mapping[str, PathChange], ...]] = {}
    faults: list[Fault] = []
    for commit, identifier in identifiers.items():
        if identifier is None:
            # The whole range's cumulative diff is empty, so gate 7's patch
            # clause already reports that it cannot identify the range. No
            # prefix comparison can change that verdict, so the scan is
            # skipped and the range is read as unscanned rather than clear.
            continue
        scan, fault = _scan_prefixes(context, commit, child_tip, horizon=horizon)
        if fault is not None:
            faults.append(dataclasses.replace(fault, tier=tier_by_commit[commit]))
        if scan is not None:
            key = range_key(commit, child_tip)
            answers[key] = scan.identifiers
            changes[key] = scan.changes
    return answers, changes, faults


def _scan_prefixes(
    context: CollectionContext,
    commit: str,
    child_tip: str,
    *,
    horizon: int,
) -> tuple[_PrefixScan | None, Fault | None]:
    """Return one range's per-prefix answers, or why it was not scanned.

    ``None`` with no fault is a range the commit list puts past the window: it
    was deliberately not scanned, so no key is recorded for it and the gate
    reads the range as unasked rather than as clear. A listing that could not
    be read is a fault, not a past-the-window answer, and carries its reason so
    the run reports what went wrong. A prefix whose identifier or per-path
    changes cannot be read abandons the whole scan, because a half-scanned
    range must not read as a range whose prefixes were all compared.

    Returns
    -------
    tuple[_PrefixScan | None, Fault | None]
        One identifier and one path-change mapping per prefix length, or no
        scan and the fault for it.

    """
    listed, fault = _prefix_commits(context, commit, child_tip)
    if listed is None:
        return None, fault
    if len(listed) > horizon:
        return None, None
    key = range_key(commit, child_tip)
    identifiers: list[str | None] = []
    changes: list[cabc.Mapping[str, PathChange]] = []
    for position in range(1, len(listed) + 1):
        answer, fault = ask(
            f"cannot identify the cumulative patch of the first {position} "
            f"commit(s) of {key}",
            functools.partial(
                context.graph.cumulative_patch_identifier, commit, listed[position - 1]
            ),
        )
        if fault is not None:
            return None, fault
        paths, fault = ask(
            f"cannot read the changes the first {position} commit(s) of {key} make",
            functools.partial(
                context.graph.changed_paths, commit, listed[position - 1]
            ),
        )
        if fault is not None:
            return None, fault
        if paths is None:
            # ``ask`` reports no answer only alongside a fault, which was
            # handled above; keeping the guard means an unexpected absence is
            # read as an unscanned range rather than as an empty change set.
            return (
                None,
                Fault(
                    f"cannot read the changes the first {position} commit(s) of "
                    f"{key} make",
                    "graph_read_failed",
                ),
            )
        identifiers.append(answer)
        changes.append(paths)
    return _PrefixScan(tuple(identifiers), tuple(changes)), None


def _prefix_commits(
    context: CollectionContext, commit: str, child_tip: str
) -> tuple[tuple[str, ...] | None, Fault | None]:
    """Return the replay range's commits oldest first, or the listing fault."""
    answer, fault = ask(
        f"cannot list the commits of {range_key(commit, child_tip)} for its prefixes",
        functools.partial(context.graph.commits_in_range, commit, child_tip),
    )
    if fault is not None:
        return None, fault
    return tuple(answer or ()), None


def _ambiguous_matches(
    commits: tuple[str, ...],
    prefixes: tuple[cabc.Mapping[str, PathChange], ...],
    landing: cabc.Mapping[str, PathChange],
) -> tuple[str, ...]:
    """Find ambiguous returns to landed path states independently of whole trees."""
    states: dict[str, set[tuple[str, str] | None]] = {}
    found: list[str] = []
    for commit, changes in zip(commits, prefixes, strict=True):
        _record_intermediate_states(states, changes, landing)
        if _returned_landed_paths(states, changes, landing):
            found.append(commit)
    return tuple(found)


def _returned_landed_paths(
    states: dict[str, set[tuple[str, str] | None]],
    changes: cabc.Mapping[str, PathChange],
    landing: cabc.Mapping[str, PathChange],
) -> bool:
    """Close each path interval as soon as its landed state is restored."""
    returned = {
        path: states.pop(path)
        for path in tuple(states)
        if path not in changes or changes[path].after == landing[path].after
    }
    return _ambiguous_restoration(returned, landing)


def _record_intermediate_states(
    states: dict[str, set[tuple[str, str] | None]],
    changes: cabc.Mapping[str, PathChange],
    landing: cabc.Mapping[str, PathChange],
) -> None:
    """Keep distinct deviations on inherited paths until each path is restored."""
    for path in changes.keys() & landing.keys():
        state = changes[path].after
        if changes[path].before != landing[path].after:
            continue
        if state != landing[path].after:
            states.setdefault(path, set()).add(state)


def _ambiguous_restoration(
    states: cabc.Mapping[str, set[tuple[str, str] | None]],
    landing: cabc.Mapping[str, PathChange],
) -> bool:
    """Detect a reset or several states that cannot prove a simple child edit."""
    return any(
        len(observed) > 1 or landing[path].before in observed
        for path, observed in states.items()
    )
