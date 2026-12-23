"""``git wheresat``'s value types.

This module is the vocabulary every other ``wheresat`` module exchanges: the
evidence kinds and their tiers, the boundary candidates, the graph facts a
candidate is judged against, the eight named gates, and the three assessments
the command can reach. Nothing here reads or writes anything — no Git, no
filesystem, no network, and no process — so the forensic paths are data rather
than behaviour: a boundary that came from a rewritten parent, a gate that could
not be answered, and a record a later integration superseded are all values a
test can build without a repository.

Its intra-package import is :mod:`git_donkey.stack_records`, for the identity
type the command shares with ``git donkey`` and ``git plonk``. The dependency
runs one way, from this command's types towards the shared contract, never
back.
"""

from __future__ import annotations

import dataclasses
import enum
import re
import types
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import datetime as dt

    from git_donkey import stack_records
    from git_donkey.wheresat_errors import FailureClass


class Ancestry(enum.StrEnum):
    """Answer to one ancestry question, including "could not tell"."""

    ANCESTOR = "ancestor"
    NOT_ANCESTOR = "not-ancestor"
    UNKNOWN = "unknown"


class EvidenceTier(enum.StrEnum):
    """How much weight a boundary candidate may carry."""

    ATTESTED = "attested"
    DERIVED = "derived"
    INFERRED = "inferred"


class EvidenceKind(enum.StrEnum):
    """Where a boundary candidate came from."""

    STACK_RECORD_BIRTH = "stack-record-birth"
    STACK_RECORD_REFRESHED = "stack-record-refreshed"
    SHARED_RECORD = "shared-record"
    PULL_REQUEST_HEAD = "pull-request-head"
    MERGE_BASE = "merge-base"
    FORK_POINT = "fork-point"
    TREE_IDENTITY = "tree-identity"
    PATCH_IDENTITY = "patch-identity"


TIERS: typ.Final[cabc.Mapping[EvidenceKind, EvidenceTier]] = types.MappingProxyType({
    EvidenceKind.STACK_RECORD_BIRTH: EvidenceTier.ATTESTED,
    EvidenceKind.STACK_RECORD_REFRESHED: EvidenceTier.ATTESTED,
    EvidenceKind.SHARED_RECORD: EvidenceTier.ATTESTED,
    EvidenceKind.PULL_REQUEST_HEAD: EvidenceTier.ATTESTED,
    EvidenceKind.MERGE_BASE: EvidenceTier.DERIVED,
    EvidenceKind.FORK_POINT: EvidenceTier.DERIVED,
    EvidenceKind.TREE_IDENTITY: EvidenceTier.INFERRED,
    EvidenceKind.PATCH_IDENTITY: EvidenceTier.INFERRED,
})
"""The single place the tier of each evidence kind is decided.

A candidate's class is not chosen by the collector but by this table, through
:func:`candidate_for`, so a source cannot declare inferred evidence and hand
the assessment an attested candidate.
"""


@dataclasses.dataclass(frozen=True, slots=True)
class RungOutcome:
    """What one collection rung answered, for the orchestrator to record.

    Attributes
    ----------
    kind : EvidenceKind
        The rung's evidence kind, whose tier the observation is labelled with.
    outcome : typ.Literal["success", "empty", "failure"]
        What became of the rung's question.
    error_kind : FailureClass | None
        The bounded class of the failure, when the rung could not answer.

    """

    kind: EvidenceKind
    outcome: typ.Literal["success", "empty", "failure"]
    error_kind: FailureClass | None = None


_RECORD_EVIDENCE_KINDS: typ.Final = frozenset({
    EvidenceKind.STACK_RECORD_BIRTH,
    EvidenceKind.STACK_RECORD_REFRESHED,
})


class GateOutcome(enum.StrEnum):
    """Result of one validation gate."""

    PASSED = "passed"
    FAILED = "failed"
    INDETERMINATE = "indeterminate"


class GateName(enum.StrEnum):
    """The gates, in the order every report lists them."""

    PARENT_IDENTITY_MATCHES = "parent-identity-matches"
    PARENT_MERGED = "parent-merged"
    LANDED_REACHABLE_FROM_TARGET = "landed-reachable-from-target"
    BOUNDARY_IS_ANCESTOR_OF_CHILD = "boundary-is-ancestor-of-child"
    REPLAY_RANGE_NON_EMPTY = "replay-range-non-empty"
    PARENT_HISTORY_INTACT = "parent-history-intact"
    REPLAY_RANGE_EXCLUDES_LANDED_WORK = "replay-range-excludes-landed-work"
    RECORD_NOT_SUPERSEDED = "record-not-superseded"


GATE_NAMES: typ.Final[tuple[GateName, ...]] = tuple(GateName)
"""Every gate, in the order the procedure lists them and reports them."""


type OrderingUncertainty = typ.Literal["incomplete", "overlapping"]
"""Pure reason a refresh interval cannot order the forge integration."""


@dataclasses.dataclass(frozen=True, slots=True)
class CommitRange:
    """Commits one question returned, and whether the answer was cut short.

    ``truncated`` is carried rather than inferred from a count, because a range
    cut short by the heuristic window must never read as a complete one: the
    report says how much of the history it saw.
    """

    commits: tuple[str, ...]
    truncated: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class PathChange:
    """How one path differs between two commits.

    ``before`` and ``after`` are the path's ``(mode, blob)`` states on either
    side of the diff, or ``None`` where the path is absent — an added path has
    no before state and a deleted one no after state. Keeping both states lets
    two diffs be compared for the same change to one path even when their patch
    identifiers differ because they also changed other paths.
    """

    before: tuple[str, str] | None
    after: tuple[str, str] | None


COMMIT_ABBREVIATION: typ.Final = 7
"""How much of an object ID a reason or a report renders.

Shorter than a full object ID by design: the renderings are for a reader who is
about to paste one of them into Git, and every place that abbreviates a commit
abbreviates it the same way so two renderings of one commit are recognizable as
one commit.
"""


def range_key(base: str, tip: str) -> str:
    """Return the key a range's contents are stored under.

    Parameters
    ----------
    base : str
        Commit the range excludes.
    tip : str
        Commit the range includes up to.

    Returns
    -------
    str
        The range in ``git rev-list``'s own spelling, so the port that lists a
        range and the policy that reads it cannot disagree about which range a
        recorded answer belongs to.

    Examples
    --------
    >>> range_key("aaa", "bbb")
    'aaa..bbb'

    """
    return f"{base}..{tip}"


_OP_ID_PATTERN: typ.Final = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
r"""What an operation id's alphabet is, with nothing else permitted.

The pattern is anchored at both ends by construction rather than by the
caller's use of :func:`re.match`, so an id is the whole of what it is matched
against however it is applied: with ``\Z`` alone a search over ``a b`` would
find ``b`` inside it and call that an id. It settles the character set, the
length, and the first character between them: a nested namespace, a leading
hyphen a command line could read as another option, a colon, and whitespace
are all refused here. The Git adapter applies Git's own ref rules on top of this
alphabet when an operation id names a ref path.
"""


def validate_op_id(op_id: str) -> str:
    """Return ``op_id``, refusing one that may not name a run's namespace.

    The operation id is the one command-line value that reaches a ref path, so
    it is checked before anything is built from it: an id that could escape the
    evidence namespace, nest one run inside another, or be read as an option
    would have the run write refs a later release cannot recognize as its own.

    The rule here is this module's pure one: an id is one path component and
    holds no ``/``, so it cannot nest a namespace inside another run's. Git's
    own rules for a ref path component are applied by the Git adapter when the
    id is used to build a ref namespace.

    Parameters
    ----------
    op_id : str
        Operation id, or a generated identifier.

    Returns
    -------
    str
        The id, unchanged.

    Raises
    ------
    ValueError
        If the id is empty, longer than 64 characters, holds a character
        outside letters, digits, dots, hyphens, and underscores, or does not
        start with a letter or digit.

    """
    if not _OP_ID_PATTERN.match(op_id):
        msg = (
            f"invalid operation id {op_id!r}: an op-id must start with a letter "
            "or digit and hold only letters, digits, dots, hyphens, and "
            "underscores, in at most 64 characters"
        )
        raise ValueError(msg)
    return op_id


@dataclasses.dataclass(frozen=True, slots=True)
class AttestedCandidate:
    """A boundary recorded by a deliberate act naming the exact commit."""

    commit: str
    kind: EvidenceKind
    source: str
    supporting: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class DerivedCandidate:
    """A boundary computed from surviving history; needs a second source."""

    commit: str
    kind: EvidenceKind
    source: str
    supporting: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class InferredCandidate:
    """A boundary suggested by content comparison; never establishing."""

    commit: str
    kind: EvidenceKind
    source: str
    supporting: tuple[str, ...] = ()


type Candidate = AttestedCandidate | DerivedCandidate | InferredCandidate
type Establishing = AttestedCandidate | DerivedCandidate


def candidate_for(
    commit: str,
    kind: EvidenceKind,
    *,
    source: str,
    supporting: tuple[str, ...] = (),
) -> Candidate:
    """Return a candidate of the class the tier of ``kind`` demands.

    Parameters
    ----------
    commit : str
        Commit the evidence names as the boundary.
    kind : EvidenceKind
        The method of observation, which is what corroboration is counted by:
        two questions put by one method are one source between them.
    source : str
        Label naming the question this evidence answered, for the report to
        print beside the kind.
    supporting : tuple[str, ...], optional
        Further statements naming the same commit.

    Returns
    -------
    Candidate
        An attested, derived, or inferred candidate, chosen by ``TIERS``.

    """
    match TIERS[kind]:
        case EvidenceTier.ATTESTED:
            return AttestedCandidate(commit, kind, source, supporting)
        case EvidenceTier.DERIVED:
            return DerivedCandidate(commit, kind, source, supporting)
        case _:
            return InferredCandidate(commit, kind, source, supporting)


def demoted(candidate: AttestedCandidate) -> DerivedCandidate:
    """Return ``candidate`` as the candidate a failed gate demotes it to."""
    return DerivedCandidate(
        commit=candidate.commit,
        kind=candidate.kind,
        source=candidate.source,
        supporting=candidate.supporting,
    )


def is_record_kind(kind: EvidenceKind) -> bool:
    """Return whether ``kind`` is evidence a stack record supplied.

    Parameters
    ----------
    kind : EvidenceKind
        Evidence kind to classify.

    Returns
    -------
    bool
        Whether a stack record is what named this boundary, which is what
        decides whether the record's own history question applies to it.

    """
    return kind in _RECORD_EVIDENCE_KINDS


def record_evidence_kind(evidence: str) -> EvidenceKind | None:
    """Return the evidence kind a stack record's ``evidence`` value names.

    Parameters
    ----------
    evidence : str
        Value of the record's ``stackBaseEvidence`` key.

    Returns
    -------
    EvidenceKind | None
        The kind, or ``None`` when the value is one this version does not
        classify. Such a record is reported as a fault rather than read as some
        other tier's evidence: the record was written deliberately, so an
        unreadable value is a version mismatch and not a weak claim.

    """
    try:
        kind = EvidenceKind(evidence)
    except ValueError:
        return None
    return kind if kind in _RECORD_EVIDENCE_KINDS else None


@dataclasses.dataclass(frozen=True, slots=True)
class GateResult:
    """One named gate, its outcome, its applicability, and why.

    ``applicable`` is false for a gate whose subject the run never set out to
    use. Such a gate carries ``GateOutcome.INDETERMINATE`` because it answered
    nothing, and the flag is what tells the report to render it as not
    applicable rather than as a question that went unanswered. Applicability is
    decided from the run's inputs, so a fault cannot shrink the gate set.
    ``ordering_uncertainty`` names a typed Gate 8 diagnostic for the outer
    observation adapter. It contains no report text or provider values and does
    not change eligibility, verdicts or the report wire shape.
    """

    name: GateName
    outcome: GateOutcome
    detail: str
    applicable: bool = True
    ordering_uncertainty: OrderingUncertainty | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class ParentPullRequest:
    """The parent pull request's merge state and refs.

    ``head_fetched_from`` names the repository the head ref was actually
    fetched from, which gate 1 compares against ``head_repository``: a head
    fetched from anywhere else is not the commit the pull request reports,
    however similar the two names are.
    """

    identity: stack_records.PullRequestIdentity
    merged: bool
    merged_at: str | None
    head_sha: str
    head_ref: str
    head_repository: str
    head_fetched_from: str | None
    base_ref: str
    base_repository: str
    landed: str | None
    stacked: bool
    merge_instant: dt.datetime | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class RefObservation:
    """An opaque ref snapshot, or the retained reason it could not be read.

    Parameters
    ----------
    snapshot : str | None
        Adapter-owned observation, compared only for equality; ``None`` on failure.
    failure : str | None, optional
        Why the observation could not be obtained, reported by the evidence rung.

    """

    snapshot: str | None
    failure: str | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class BoundaryRequest:
    """Everything the user asked for, resolved to immutable object IDs.

    ``parent`` is set when the user named a pull request rather than when one
    was discovered, because it records what the run set out to consult: that is
    what decides whether the gates about a parent are applicable, so a run that
    named a parent it could not resolve refuses instead of establishing a
    boundary no gate examined.

    ``heuristic_window`` is how many of the target's newest commits a
    deep run compares the child against. It is the run's own bound rather
    than a rung's, because it is what the user asked for and what the scan's
    cost is linear in, and it has no default: a construction site that forgot it
    would be a run that silently scanned someone else's idea of a window.

    ``target_observation`` is the optional opaque pre-resolution ref snapshot.
    The collector compares it for equality without interpreting its encoding.
    A retained read failure belongs to the derived source and leaves stronger
    independent evidence assessable.
    """

    branch: str
    child_tip: str
    target: str
    parent: stack_records.PullRequestIdentity | None
    deep: bool
    heuristic_window: int
    offline: bool
    target_observation: RefObservation | None = None


class GitOperation(enum.StrEnum):
    """A Git operation a worktree can be stopped in the middle of."""

    REBASE = "rebase"
    MERGE = "merge"
    CHERRY_PICK = "cherry-pick"
    REVERT = "revert"
    BISECT = "bisect"


@dataclasses.dataclass(frozen=True, slots=True)
class WorktreeState:
    """What the worktree holding the child branch is in the middle of.

    A branch no worktree holds has no working tree, and so reports nothing: the
    state is what a warning about the replay command is read from, and a branch
    that is checked out nowhere cannot have one. ``dirty`` counts changes to
    tracked files only, because those are what a replay refuses to run over;
    untracked files are reported as neither clean nor dirty in this record and
    are deliberately not part of the state.
    """

    operation: GitOperation | None
    dirty: bool


@dataclasses.dataclass(frozen=True, slots=True)
class GraphFacts:
    """Every graph answer the assessment needs, collected eagerly.

    This record holds data, never callables and never an adapter handle, so the
    assessment cannot reach the repository and a property test can build an
    arbitrary graph without one. ``child_history`` is what makes the partition
    checkable: the included commits are the child's history below the boundary,
    and the excluded ones are what the boundary's own history contributes to
    it.

    ``ancestry`` is keyed by the ordered pair that was asked about. A pair the
    run never asked about is absent, and absent reads as ``Ancestry.UNKNOWN``:
    a question never put to Git is not a negative answer.

    ``landed_twins`` is keyed the same way the replay ranges are, and names the
    commits carrying landed content or ambiguously rebuilding a landed path.
    A whole-tree match and a path return can both name such a commit. It is
    the fact that survives a parent being rewritten: a rebase or an amend
    changes which commits hold the parent's work, and the merge that follows
    still lands that work as one commit, so the content says what the commit
    identities no longer do. An empty tuple is a question that was put and
    found nothing; a key that is absent is a question that was never put.
    """

    parent_head: str | None
    landed: str | None
    ancestry: cabc.Mapping[tuple[str, str], Ancestry]
    range_contents: cabc.Mapping[str, CommitRange]
    range_minus_parent: cabc.Mapping[str, CommitRange]
    landed_twins: cabc.Mapping[str, tuple[str, ...]]
    child_history: CommitRange
    cumulative_patch: cabc.Mapping[str, str | None]
    landed_patch: str | None
    record_recorded_from: str | None
    recorded_target: str | None = None
    recorded_at: dt.datetime | None = None
    recorded_until: dt.datetime | None = None
    # Merge commits per replay range, keyed the way the ranges are. A range key
    # absent here was never read for merges, which is every case but a run that
    # established a boundary and is about to print a replay plan.
    range_merges: cabc.Mapping[str, tuple[str, ...]] = dataclasses.field(
        default_factory=dict
    )
    # The cumulative patch identifier of each prefix of a replay range, keyed
    # the way the ranges are, one entry per prefix length. A key absent here is
    # a range whose prefixes were never computed — every range longer than the
    # run's window — and absent reads as indeterminate, never as a clear range.
    prefix_patches: cabc.Mapping[str, tuple[str | None, ...]] = dataclasses.field(
        default_factory=dict
    )
    # The per-path changes the landed commit makes against its first parent.
    # ``None`` is a read that was not made or faulted; an empty mapping is a
    # landing that changed no path and is still an answer.
    landed_changes: cabc.Mapping[str, PathChange] | None = None
    # The cumulative per-path changes each prefix of a replay range makes,
    # keyed like prefix_patches and aligned one mapping per prefix length. A
    # key absent here is a range whose path changes were not read, which reads
    # as indeterminate rather than as a range that changed nothing.
    prefix_changes: cabc.Mapping[str, tuple[cabc.Mapping[str, PathChange], ...]] = (
        dataclasses.field(default_factory=dict)
    )


@dataclasses.dataclass(frozen=True, slots=True)
class Established:
    """A boundary that cleared every applicable gate."""

    old_base: str
    support: tuple[Establishing, ...]
    included: tuple[str, ...]
    excluded: tuple[str, ...]
    included_truncated: bool
    excluded_truncated: bool
    gates: tuple[GateResult, ...]
    durable_ref: str | None
    # The merge commits among ``included``, which a default replay range cannot
    # reproduce: a merge records a resolution that exists on neither parent.
    included_merges: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class Unresolved:
    """No candidate could establish a boundary, and the evidence is complete."""

    candidates: tuple[Candidate, ...]
    gates: tuple[GateResult, ...]
    reasons: tuple[str, ...]


@dataclasses.dataclass(frozen=True, slots=True)
class Indeterminate:
    """The repository or the forge could not answer."""

    candidates: tuple[Candidate, ...]
    gates: tuple[GateResult, ...]
    reasons: tuple[str, ...]


type Assessment = Established | Unresolved | Indeterminate
