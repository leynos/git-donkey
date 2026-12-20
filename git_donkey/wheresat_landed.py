"""Gate 7: what a replay range replays of the work the parent already landed.

Gate 7 asks one question of a replay range and answers it with four clauses
combined by the worse answer: whether the range reaches the parent's history,
whether its cumulative patch is the landing's, whether any commit carries the
landed tree, and whether any prefix of the range applies the landing's work.
The four live here, apart from :mod:`git_donkey.wheresat_gates`, because the
prefix clause and its per-path comparison are a substantial body of decision
logic with its own vocabulary; the gate table imports this module's evaluator
and its public helpers rather than restating them.

Every answer arrives in a
:class:`~git_donkey.wheresat_records.GraphFacts` value, so nothing here reaches
a repository, a filesystem, or a network. The patch and path comparisons are
model-checked by ``scripts/verify_wheresat_prefix.py``.
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git_donkey.wheresat_records import (
    COMMIT_ABBREVIATION,
    CommitRange,
    GateName,
    GateOutcome,
    GateResult,
    GraphFacts,
    OrderingUncertainty,
    PathChange,
    range_key,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_NO_LANDED_WORK: typ.Final = "no parent integration is in play"
"""Why the landed-work gate does not apply without a head and an integration."""

_SEVERITY: typ.Final[cabc.Mapping[GateOutcome, int]] = {
    GateOutcome.PASSED: 0,
    GateOutcome.INDETERMINATE: 1,
    GateOutcome.FAILED: 2,
}
"""Which of two answered halves decides their gate: the worse answer wins."""

type _PrefixChanges = tuple[cabc.Mapping[str, PathChange], ...]
"""One mapping of path changes per prefix length, oldest first."""


@dataclasses.dataclass(frozen=True, slots=True)
class _Clause:
    """One half of a many-clause gate: what it decided and what it saw."""

    outcome: GateOutcome
    detail: str
    ordering_uncertainty: OrderingUncertainty | None = None


def _deciding(first: _Clause, second: _Clause, *rest: _Clause) -> _Clause:
    """Return the clause that decides their gate, which is the worse answer."""
    return max((first, second, *rest), key=_severity)


def _severity(clause: _Clause) -> int:
    """Return how much weight one clause's outcome carries."""
    return _SEVERITY[clause.outcome]


def listed_range(facts: GraphFacts, base: str, tip: str) -> CommitRange | None:
    """Return the listed contents of ``base..tip``, if the run listed them.

    Parameters
    ----------
    facts : GraphFacts
        Answers the run recorded for the graph questions its gates read.
    base : str
        Commit the range starts after.
    tip : str
        Commit the range ends at.

    Returns
    -------
    CommitRange | None
        What was listed for ``base..tip``, or ``None`` when the run recorded no
        listing of it. The two are not the same answer: an empty range is a
        listing that came back with nothing in it, and a reader that took the
        unlisted range for an empty one would decide from a question the run
        never put.

    """
    return facts.range_contents.get(range_key(base, tip))


def _range_excluding_parent(
    facts: GraphFacts, base: str, tip: str
) -> CommitRange | None:
    """Return the listed ``base..tip`` contents without the parent's history."""
    return facts.range_minus_parent.get(range_key(base, tip))


def _patch_identifier(value: str | None) -> str | None:
    """Return a patch identifier, or ``None`` when there is none to compare.

    An empty identifier is not evidence of a difference and not evidence of an
    agreement: ``git patch-id`` prints nothing for a diff that produces no
    patch, and a configured external diff driver makes it print nothing for
    every diff. Normalizing the blank here is what keeps those two cases from
    reading as a comparison that was made.

    Returns
    -------
    str | None
        The identifier without surrounding whitespace, or ``None`` when there
        is none to compare.

    """
    if value is None:
        return None
    text = value.strip()
    return text or None


def short_commit(commit: str) -> str:
    """Return the abbreviated commit a gate's detail or a reason names.

    The abbreviation is the same one the report prints, so a reader can match a
    gate's detail to a line of the report by eye.

    Returns
    -------
    str
        The commit abbreviated the way every rendered commit is.

    """
    return commit[:COMMIT_ABBREVIATION]


def _missing_parent_answer(facts: GraphFacts) -> str | None:
    """Return why the parent-side answers are missing, if they are."""
    if facts.parent_head is None:
        return "the parent head could not be recovered"
    if facts.landed is None:
        return "no integration commit was resolved for the parent pull request"
    return None


def _suffix_clause(
    commit: str,
    child_tip: str,
    contents: CommitRange,
    without_parent: CommitRange,
) -> _Clause:
    """Whether the replay range holds commits the parent's history reaches."""
    key = range_key(commit, child_tip)
    # ``without_parent`` is the same listing with the commits the parent's head
    # reaches taken out, so what it holds is what the parent does not already
    # have — and a commit of the range absent from it is one the parent does.
    parent_lacks = set(without_parent.commits)
    landed_work = [one for one in contents.commits if one not in parent_lacks]
    if landed_work:
        return _Clause(
            GateOutcome.FAILED,
            f"{key} still holds {len(landed_work)} commit(s) the parent head reaches",
        )
    return _Clause(
        GateOutcome.PASSED,
        f"{key} holds no commit the parent head reaches",
    )


def _patch_clause(commit: str, facts: GraphFacts) -> _Clause:
    """Whether the range's cumulative patch is the patch the parent landed."""
    mine = _patch_identifier(facts.cumulative_patch.get(commit))
    theirs = _patch_identifier(facts.landed_patch)
    if mine is None or theirs is None:
        return _Clause(
            GateOutcome.INDETERMINATE,
            "no cumulative patch identifier could be compared with the landed commit's",
        )
    if mine == theirs:
        return _Clause(
            GateOutcome.FAILED,
            "the replay range applies exactly the patch the landed commit does",
        )
    return _Clause(
        GateOutcome.PASSED,
        "the replay range's cumulative patch differs from the landed commit's",
    )


def _prefix_clause(commit: str, child_tip: str, facts: GraphFacts) -> _Clause:
    """Whether a prefix of the replay range applies work the parent landed.

    The three whole-range checks ask whether the range *as a whole* re-applies
    landed work, which a range that inherits it beside its own does not: an
    inherited ``a`` beside a child ``c`` reaches none of the rewritten head,
    has a cumulative patch of ``a`` plus ``c``, and carries no landed tree. So
    every prefix of the range is compared as well. A prefix that applies the
    landed patch exactly fails here — the range's first commit applies ``a``
    alone, so replaying the range re-applies what the parent already landed.

    A patch identifier is not enough on its own. A single replay commit can
    combine the landed work ``a`` with child work ``c``; its cumulative patch
    is ``a`` plus ``c`` rather than ``a``, so its identifier differs and the
    comparison above misses it. Every prefix's per-path changes are therefore
    compared with the landing's, and a prefix that makes the landing's exact
    change to a path the landing changed fails the clause. A prefix that
    touches a path the landing changed in any other way is ``INDETERMINATE``:
    the evidence cannot establish whether the range re-applies that work, and
    an overlap that cannot be shown safe is never passed. A prefix that starts
    from the state the landing produced is building on the landed content
    rather than re-applying it, and one that touches disjoint paths is clear.

    The scan is the run's own window wide, because a prefix costs a diff, a
    patch identifier and a raw diff per position. A range longer than the
    window was not scanned, and a scan that could not be completed leaves no
    prefix list either. An unscanned range is not a clear one: the clause
    answers that it could not tell rather than that the range is clean, without
    claiming which of those reasons left the list absent.

    Returns
    -------
    _Clause
        ``FAILED`` when a prefix applies the landed patch or re-applies the
        landing's exact change to a path, ``INDETERMINATE`` when the range was
        never scanned, when path evidence is missing, or when a prefix overlaps
        the landing in a way that cannot be shown safe, and ``PASSED``
        otherwise.

    """
    key = range_key(commit, child_tip)
    prefixes = facts.prefix_patches.get(key)
    if prefixes is None:
        return _Clause(
            GateOutcome.INDETERMINATE,
            "prefix comparison unavailable: no prefix of the replay range was "
            "compared with the landed patch",
        )
    theirs = _patch_identifier(facts.landed_patch)
    if theirs is None:
        return _Clause(
            GateOutcome.INDETERMINATE,
            "no landed patch identifier could be compared with the range's prefixes",
        )
    matched = _matching_prefix(prefixes, theirs)
    if matched is not None:
        return _Clause(
            GateOutcome.FAILED,
            f"prefix of {matched} commit(s) of {key} applies exactly the patch "
            "the parent landed",
        )
    return _prefix_changes_clause(key, prefixes, facts)


def _matching_prefix(prefixes: tuple[str | None, ...], theirs: str) -> int | None:
    """Return the first prefix length whose patch identifier is the landing's.

    A prefix whose identifier is ``None`` or blank has an empty cumulative
    diff: Git reports no identifier only when the prefix's tree is its base's,
    so it changes no path at all. That is a comparison the run did make, not an
    unasked question; the path evidence still has to be present before the
    range may pass. A change such as a mode alone is not this case —
    ``git patch-id`` identifies it like any other diff.

    Returns
    -------
    int | None
        The one-based prefix length of the first match, or ``None``.

    """
    return next(
        (
            length
            for length, identifier in enumerate(prefixes, start=1)
            if _patch_identifier(identifier) == theirs
        ),
        None,
    )


def _prefix_changes_clause(
    key: str,
    prefixes: tuple[str | None, ...],
    facts: GraphFacts,
) -> _Clause:
    """Compare each prefix's path changes with the changes the parent landed."""
    evidence = _prefix_path_evidence(key, prefixes, facts)
    if evidence is None:
        return _Clause(
            GateOutcome.INDETERMINATE,
            f"the changes {key}'s prefixes make were not all compared with the "
            "changes the parent landed",
        )
    changes, landed = evidence
    findings: list[_Clause] = []
    for length, prefix in enumerate(changes, start=1):
        for path in sorted(prefix.keys() & landed.keys()):
            finding = _prefix_path_clause(
                length, key, path, (prefix[path], landed[path])
            )
            if finding is not None:
                findings.append(finding)
    if findings:
        return max(findings, key=_severity)
    return _Clause(
        GateOutcome.PASSED,
        f"none of the {len(prefixes)} prefix(es) of {key} applies the patch or "
        "change the parent landed",
    )


def _prefix_path_evidence(
    key: str,
    prefixes: tuple[str | None, ...],
    facts: GraphFacts,
) -> tuple[_PrefixChanges, cabc.Mapping[str, PathChange]] | None:
    """Return the range's prefix and landing path changes when all were read.

    Returns
    -------
    tuple[_PrefixChanges, collections.abc.Mapping[str, PathChange]] | None
        One change mapping per prefix and the landing's changes, or ``None``
        when either read is missing or the prefix answers do not align.

    """
    changes = facts.prefix_changes.get(key)
    landed = facts.landed_changes
    if changes is None or landed is None:
        return None
    if len(changes) != len(prefixes):
        return None
    return changes, landed


def _prefix_path_clause(
    length: int,
    key: str,
    path: str,
    pair: tuple[PathChange, PathChange],
) -> _Clause | None:
    """Return how one path the landing and a prefix both changed decides it.

    Paths are compared as their ``(mode, blob)`` state before and after each
    diff, so two diffs that make the same change to one path compare equal even
    when their patch identifiers differ because of other paths. The landing
    always changes the path it reports, so ``theirs.before`` and
    ``theirs.after`` differ.

    Returns
    -------
    _Clause | None
        ``FAILED`` when the prefix makes exactly the change the landing made,
        ``INDETERMINATE`` when it touches the path in any other way, and
        ``None`` when the prefix builds on the state the landing produced.

    """
    mine, theirs = pair
    if mine.before == theirs.before and mine.after == theirs.after:
        return _Clause(
            GateOutcome.FAILED,
            f"prefix of {length} commit(s) of {key} re-applies the change the "
            f"parent landed to {path}",
        )
    if mine.before == theirs.after:
        return None
    return _Clause(
        GateOutcome.INDETERMINATE,
        f"prefix of {length} commit(s) of {key} changes {path}, which the "
        "parent's landing also changed, without re-applying its change or "
        "building on it",
    )


def _tree_clause(commit: str, child_tip: str, facts: GraphFacts) -> _Clause:
    """Whether the range holds a commit carrying the landed commit's content.

    The clause is what answers a parent that was rewritten before it was
    merged. The suffix clause reads the parent head's reach, and a rewrite
    leaves the parent's old commits reached by nothing; the landed content,
    though, is still the content the range replays, because the rewrite kept
    it and the merge landed it. A range holding any commit with that tree
    carries work the target has already taken, so replaying the range onto the
    target would apply it a second time.

    Returns
    -------
    _Clause
        FAILED when the range holds such a commit, PASSED when the comparison
        was made and found none, and INDETERMINATE when the comparison was never
        made, which reads as an unanswered question and never as a clean range.

    """
    key = range_key(commit, child_tip)
    twins = facts.landed_twins.get(key)
    if twins is None:
        return _Clause(
            GateOutcome.INDETERMINATE,
            f"{key} was not compared with the landed commit's content",
        )
    if twins:
        return _Clause(
            GateOutcome.FAILED,
            f"{key} holds {short_commit(twins[0])}, which carries the content the "
            "landed commit carries",
        )
    return _Clause(
        GateOutcome.PASSED,
        f"{key} holds no commit carrying the content the landed commit carries",
    )


def _landed_work_is_in_scope(facts: GraphFacts, *, parent_gates: bool) -> bool:
    """Whether the run can tell which work the parent already landed.

    The gate applies either because the run asked the parent's pull request
    about it, or because the graph named both the parent's head and the commit
    it landed — and the second is only half an answer until both are known.

    Returns
    -------
    bool
        Whether the gate has a subject to judge.

    """
    return parent_gates or (facts.parent_head is not None and facts.landed is not None)


def replay_range_excludes_landed(
    facts: GraphFacts,
    *,
    parent_gates: bool,
    commit: str,
    child_tip: str,
) -> GateResult:
    """Gate 7: the replay range holds no work the parent already landed.

    Parameters
    ----------
    facts : GraphFacts
        The graph answers the clauses read.
    parent_gates : bool
        Whether the run set out to consult a parent pull request.
    commit : str
        The candidate boundary commit.
    child_tip : str
        The child branch's tip.

    Returns
    -------
    GateResult
        The gate's result: not applicable without a parent integration,
        indeterminate when an answer it needs is missing, or the worse of the
        four clauses.

    """
    name = GateName.REPLAY_RANGE_EXCLUDES_LANDED_WORK
    if not _landed_work_is_in_scope(facts, parent_gates=parent_gates):
        return GateResult(
            name, GateOutcome.INDETERMINATE, _NO_LANDED_WORK, applicable=False
        )
    missing = _missing_parent_answer(facts)
    if missing is not None:
        return GateResult(name, GateOutcome.INDETERMINATE, missing)
    contents = listed_range(facts, commit, child_tip)
    without_parent = _range_excluding_parent(facts, commit, child_tip)
    if contents is None or without_parent is None:
        return GateResult(
            name,
            GateOutcome.INDETERMINATE,
            f"the replay range {range_key(commit, child_tip)} was not listed",
        )
    clause = _deciding(
        _suffix_clause(commit, child_tip, contents, without_parent),
        _patch_clause(commit, facts),
        _tree_clause(commit, child_tip, facts),
        _prefix_clause(commit, child_tip, facts),
    )
    return GateResult(name, clause.outcome, clause.detail)
