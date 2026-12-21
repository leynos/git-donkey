"""Every graph question the eight gates read, asked before any gate runs.

An assessment is a pure function of values, so the questions the gates ask are
put here rather than inside the gates: a gate that reached back into the
repository from inside the verdict would make the verdict unbuildable without
one, and a property test could no longer construct an arbitrary graph and ask
what the policy makes of it.

The questions are the gates' own, and :mod:`git_donkey.wheresat_policy` is their
only reader, so the two modules are read together whenever a gate grows a
question. Nothing is asked speculatively: a run that recovered no parent head
pays for no question about one, and a pair the gates never read is never asked
about. Each question is put once per distinct operand pair, because the same
pair recurs across candidates and across gates.

The ordering question planner reuses the pure chronology decision shared with
Gate 8 only to omit irrelevant ancestry reads. It takes completed values,
returns questions without mutating answers and never decides a candidate's
verdict. The separate answer executor performs the repository reads, and Gate
8 applies the same chronology rule to the assembled facts.

A question the repository cannot answer becomes a fault and not a negative
answer, and a failed listing of the child's own history is fatal to the whole
set: every reported boundary is a partition of that history, and a partition
that cannot be shown must not be reported.
"""

from __future__ import annotations

import dataclasses
import functools
import typing as typ

from git_donkey import wheresat_ordering
from git_donkey.wheresat_collect import (
    CollectedEvidence,
    CollectionContext,
    ask,
)
from git_donkey.wheresat_faults import (
    Fault,
    strongest_tier,
)
from git_donkey.wheresat_patches import _ambiguous_matches, _patch_answers
from git_donkey.wheresat_records import (
    Ancestry,
    CommitRange,
    EvidenceKind,
    EvidenceTier,
    GateOutcome,
    GraphFacts,
    is_record_kind,
    range_key,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git_donkey.wheresat_ports import WheresatGraph
    from git_donkey.wheresat_records import PathChange


@dataclasses.dataclass(frozen=True, slots=True)
class CollectedFacts:
    """The graph answers the gates read, and the questions that failed."""

    facts: GraphFacts
    faults: tuple[Fault | str, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class _AncestryQuestion:
    """One ordered ancestry question and the candidate tier it concerns."""

    left: str
    right: str
    tier: EvidenceTier | None = None
    boundaries: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class _AncestryAnswers:
    """The ancestry answers read, and the questions that could not be put."""

    answers: cabc.Mapping[tuple[str, str], Ancestry]
    faults: tuple[Fault, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class _RangeAnswers:
    """The replay ranges read, and the listings that could not be made.

    ``without_parent`` is empty when the subtraction was not asked for, which is
    what a run that recovered no parent head or no integration commit gets: a
    mapping of nothing is how this module says "that question was not put",
    because a range listed as empty would be a different answer.
    """

    contents: cabc.Mapping[str, CommitRange]
    without_parent: cabc.Mapping[str, CommitRange]
    faults: tuple[Fault, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class _MergeAnswers:
    """The merge commits in each replay range, and the ranges not read."""

    answers: cabc.Mapping[str, tuple[str, ...]]
    faults: tuple[Fault | str, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class _TreeAnswers:
    """Replay commits repeating or ambiguously rebuilding landed content.

    Keyed by the range key gate 7 reads, with an empty tuple for a range that
    was compared and holds no such commit. A range that was never listed, or
    one whose comparison could not be finished, has no key — the same
    distinction the other answers draw, where a mapping of nothing is "that
    question was not put" and an empty listing is an answer.
    """

    twins: cabc.Mapping[str, tuple[str, ...]]
    faults: tuple[Fault, ...] = ()


def assemble_facts(
    context: CollectionContext, evidence: CollectedEvidence
) -> CollectedFacts:
    """Return every graph answer the eight gates will read, and the faults.

    The questions are the gates' own, and
    :mod:`git_donkey.wheresat_policy` is their only reader, so the two modules
    are read together whenever a gate grows a question. Nothing is asked
    speculatively: a run that recovered no parent head pays for no question
    about one, and a pair the gates never read is never asked about.

    Parameters
    ----------
    context : CollectionContext
        The run's inputs, whose ports put the questions.
    evidence : CollectedEvidence
        What the rungs produced, which decides which questions exist.

    Returns
    -------
    CollectedFacts
        The answers, and a reason for every question that could not be put. A
        failed listing of the child's own history is fatal to the whole set,
        because every reported boundary is a partition of that history and a
        partition that cannot be shown must not be reported.

    """
    history, fault = _child_history(context)
    if fault is not None:
        return CollectedFacts(_empty_facts(context, evidence), (fault.reason,))

    ancestry = _ancestry_answers(context, evidence)
    ranges = _replay_ranges(context, evidence)
    patches = _patch_answers(
        context, landed=_landed(context), commits=_tiered_commits(evidence)
    )
    trees = _tree_answers(
        context,
        evidence,
        _ReplayEvidence(
            ranges.contents, patches.landed_changes, ancestry, patches.prefix_changes
        ),
    )
    merges = _merge_answers(context, evidence)
    return CollectedFacts(
        facts=GraphFacts(
            parent_head=evidence.parent_head.commit if evidence.parent_head else None,
            landed=_landed(context),
            ancestry=ancestry.answers,
            range_contents=ranges.contents,
            range_minus_parent=ranges.without_parent,
            landed_twins=trees.twins,
            child_history=history,
            cumulative_patch=patches.identifiers,
            landed_patch=patches.landed,
            prefix_patches=patches.prefixes,
            landed_changes=patches.landed_changes,
            prefix_changes=patches.prefix_changes,
            recorded_target=evidence.recorded_target,
            recorded_at=evidence.recorded_at,
            recorded_until=evidence.recorded_until,
            record_recorded_from=evidence.recorded_from,
            range_merges=merges.answers,
        ),
        faults=(
            ancestry.faults
            + ranges.faults
            + patches.faults
            + trees.faults
            + merges.faults
        ),
    )


def _merge_answers(
    context: CollectionContext, evidence: CollectedEvidence
) -> _MergeAnswers:
    """Return the merge commits in every replay range the run listed.

    A replay range holding a merge cannot be replayed by a plain rebase,
    which drops merges under its default settings, so the report reads this
    before printing an executable plan. It is asked once per candidate, over
    the range that candidate would replay.

    Returns
    -------
    _MergeAnswers
        The merge commits per range key, and a reason for every range that
        could not be read.

    """
    child_tip = context.request.child_tip
    answers: dict[str, tuple[str, ...]] = {}
    faults: list[Fault | str] = []
    for commit, tier in _tiered_commits(evidence):
        key = range_key(commit, child_tip)
        answer, fault = ask(
            f"cannot list the merges {key}",
            functools.partial(context.graph.merge_commits_in_range, commit, child_tip),
        )
        if fault is not None:
            faults.append(Fault(fault.reason, fault.error_kind, tier=tier))
        else:
            answers[key] = tuple(answer or ())
    return _MergeAnswers(answers=answers, faults=tuple(faults))


def _ancestry_answers(
    context: CollectionContext, evidence: CollectedEvidence
) -> _AncestryAnswers:
    """Return every ancestry answer the gates read, by the pair asked about.

    Gate 4 asks whether the candidate is an ancestor of the child, gate 6
    whether it is an ancestor of the parent head, gate 3 whether the parent's
    integration commit is on the target, and gate 8 whether the recorded-from
    commit is below the child and whether the candidate is below the
    integration. Only a missing boundary needs integration ordering.

    Returns
    -------
    _AncestryAnswers
        The answers, keyed by the ordered pair asked about, and a reason for
        every pair the repository could not answer. A pair that is absent from
        the mapping reads as unknown, never as a negative answer.

    """
    initial = _answer_ancestry(context, _ancestry_pairs(context, evidence))
    ordering = _answer_ancestry(
        context, _ordering_questions(context, evidence, initial.answers)
    )
    return _AncestryAnswers(
        answers={**initial.answers, **ordering.answers},
        faults=initial.faults + ordering.faults,
    )


def _answer_ancestry(
    context: CollectionContext, questions: cabc.Iterable[_AncestryQuestion]
) -> _AncestryAnswers:
    """Ask a fixed collection of questions and return a fresh answer mapping."""
    answers: dict[tuple[str, str], Ancestry] = {}
    faults: list[Fault] = []
    for question in questions:
        left, right = question.left, question.right
        answer, fault = ask(
            f"cannot tell whether {left} is an ancestor of {right}",
            functools.partial(context.graph.is_ancestor, left, right),
        )
        if fault is not None:
            faults.append(
                dataclasses.replace(
                    fault, tier=question.tier, boundaries=question.boundaries
                )
            )
        elif answer is not None:
            answers[left, right] = answer
    return _AncestryAnswers(answers=answers, faults=tuple(faults))


def _ordering_questions(
    context: CollectionContext,
    evidence: CollectedEvidence,
    answers: cabc.Mapping[tuple[str, str], Ancestry],
) -> tuple[_AncestryQuestion, ...]:
    """Select questions with the shared pure chronology rule, without judging gates."""
    merged = context.parent.merge_instant if context.parent else None
    if (
        wheresat_ordering.integration_time_outcome(
            evidence.recorded_at, evidence.recorded_until, merged
        )
        is GateOutcome.PASSED
    ):
        return ()
    target = evidence.recorded_target
    landed = _landed(context)
    if target is None or landed is None:
        return ()
    if target == landed:
        return ()
    if not _missing_record_boundary(evidence, answers, landed):
        return ()
    if (landed, target) in answers:
        return ()
    boundaries = tuple(
        sorted({one.commit for one in evidence.candidates if is_record_kind(one.kind)})
    )
    return (_AncestryQuestion(landed, target, boundaries=boundaries),)


def _missing_record_boundary(
    evidence: CollectedEvidence,
    answers: cabc.Mapping[tuple[str, str], Ancestry],
    landed: str,
) -> bool:
    """Check whether a completed query excludes a recorded boundary."""
    return any(
        is_record_kind(one.kind)
        and answers.get((one.commit, landed)) is Ancestry.NOT_ANCESTOR
        for one in evidence.candidates
    )


def _replay_ranges(
    context: CollectionContext, evidence: CollectedEvidence
) -> _RangeAnswers:
    """Return the two range listings the gates read, and the listings that failed.

    Gates 5 and 7 read the child's own commits above the candidate boundary, and
    gate 7 reads the same range with the parent head's history subtracted. The
    subtraction is only asked for when gate 7 can apply, and gate 7 is only ever
    applicable with both a parent head and an integration commit, so a run that
    recovered neither pays for neither question.

    Returns
    -------
    _RangeAnswers
        The ranges as listed, the ranges without the parent head's history, and
        a reason for every listing that could not be made.

    """
    child_tip = context.request.child_tip
    subtract = _subtraction(context, evidence)
    contents: dict[str, CommitRange] = {}
    without_parent: dict[str, CommitRange] = {}
    faults: list[Fault] = []
    for commit, tier in _tiered_commits(evidence):
        key = range_key(commit, child_tip)
        listed, fault = _range_of(context, commit, child_tip)
        if fault is not None:
            faults.append(dataclasses.replace(fault, tier=tier))
            continue
        contents[key] = listed
        if subtract is None:
            continue
        listed, fault = _range_of(context, commit, child_tip, without=subtract)
        if fault is not None:
            faults.append(dataclasses.replace(fault, tier=tier))
        else:
            without_parent[key] = listed
    return _RangeAnswers(
        contents=contents, without_parent=without_parent, faults=tuple(faults)
    )


def _range_of(
    context: CollectionContext,
    commit: str,
    child_tip: str,
    *,
    without: str | None = None,
) -> tuple[CommitRange, Fault | None]:
    """Return the commits one range holds, or why the listing was not made.

    Parameters
    ----------
    context : CollectionContext
        The run's inputs, whose graph lists the range.
    commit : str
        Boundary the range is listed above, exclusive.
    child_tip : str
        Child tip the range is listed down to.
    without : str | None, optional
        History to subtract from the listing, which gate 7 asks for and the
        other readers of a range do not.

    Returns
    -------
    tuple[CommitRange, Fault | None]
        The range as listed and no fault, or no commits and the fault the
        repository reported when it would not list them.

    """
    key = range_key(commit, child_tip)
    listed = functools.partial(context.graph.commits_in_range, commit, child_tip)
    question = f"cannot list the commits {key}"
    if without is not None:
        question = f"{question} without {without}"
        listed = functools.partial(listed, not_reachable_from=without)
    answer, fault = ask(question, listed)
    if fault is not None:
        return CommitRange(()), fault
    return CommitRange(tuple(answer or ())), None


@dataclasses.dataclass(frozen=True, slots=True)
class _ReplayEvidence:
    """Previously collected answers needed to distinguish inherited content."""

    contents: cabc.Mapping[str, CommitRange]
    landing: cabc.Mapping[str, PathChange] | None
    ancestry: _AncestryAnswers
    prefixes: cabc.Mapping[str, tuple[cabc.Mapping[str, PathChange], ...]]


def _tree_answers(
    context: CollectionContext, evidence: CollectedEvidence, replay: _ReplayEvidence
) -> _TreeAnswers:
    """Return replay commits repeating or ambiguously rebuilding landed content.

    Gate 7 reads this beside the two listings it already has: a range holding
    a commit that applies the landed commit's tree carries content the target
    has already taken, and replaying it onto the target would apply that
    content a second time. The question is asked from the landed commit's side
    rather than from the parent head's, so it survives the parent being
    rewritten: an amend leaves the content where it was and changes which
    commit holds it. It is asked of the commits that apply a change, because a
    commit that changes nothing is dropped by a replay rather than applied,
    and one sits at the boundary's own tree without applying anything — a
    squash-merged parent leaves its content on the trunk, so the child's first
    commit above the boundary sits at that content whenever it carries none of
    its own.

    The comparison is only worth making when gate 7 can apply, and only over
    the ranges that were listed. Trees are read once per commit per run even
    though the ranges nest, because a listing is a set of commits and the same
    commit is above every candidate below it.

    Parameters
    ----------
    context : CollectionContext
        The run's inputs, whose ports put the questions.
    evidence : CollectedEvidence
        What the rungs produced, which decides whether any question exists.
    replay : _ReplayEvidence
        Range listings, landing changes and candidate ancestry.

    Returns
    -------
    _TreeAnswers
        The matching commits per range key, and a reason for every tree that
        could not be read.

    """
    landed = _landed(context)
    if landed is None or evidence.parent_head is None:
        return _TreeAnswers(twins={})
    trees: dict[str, str] = {}
    tree, fault = _tree_of(context.graph, landed, trees)
    if fault is not None:
        return _TreeAnswers(twins={}, faults=(fault,))

    comparison = _TreeComparison(
        context.graph,
        context.request.child_tip,
        tree,
        trees,
        _landing_comparison(context.graph, replay.landing),
    )
    twins: dict[str, tuple[str, ...]] = {}
    faults: list[Fault] = []
    for boundary, tier in _tiered_commits(evidence):
        key = range_key(boundary, context.request.child_tip)
        if key not in replay.contents:
            continue
        compared, fault = comparison.for_range(boundary, replay)
        if fault is not None:
            faults.append(dataclasses.replace(fault, tier=tier))
        else:
            twins[key] = compared
    return _TreeAnswers(twins=twins, faults=tuple(faults))


@dataclasses.dataclass(frozen=True, slots=True)
class _TreeComparison:
    """The landed tree and answers shared across one run's nested ranges."""

    graph: WheresatGraph
    child_tip: str
    tree: str
    trees: dict[str, str]
    repeats: cabc.Callable[[str], tuple[bool, Fault | None]]

    def matching_changes(
        self, commits: tuple[str, ...]
    ) -> tuple[tuple[str, ...], Fault | None]:
        """Find changing commits that carry the landed tree through read queries."""
        return _twins(self.graph, self.tree, commits, self.trees)

    def for_range(
        self, boundary: str, replay: _ReplayEvidence
    ) -> tuple[tuple[str, ...], Fault | None]:
        """Compare a range after matching its commits against the landed tree."""
        key = range_key(boundary, self.child_tip)
        matches, fault = self.matching_changes(replay.contents[key].commits)
        if fault is not None:
            return matches, fault
        return self._inherited_content(boundary, replay, matches)

    def _inherited_content(
        self, boundary: str, replay: _ReplayEvidence, matches: tuple[str, ...]
    ) -> tuple[tuple[str, ...], Fault | None]:
        """Apply restoration clearance only to content inherited by this child."""
        key = range_key(boundary, self.child_tip)
        if (
            replay.ancestry.answers.get((boundary, self.child_tip))
            is not Ancestry.ANCESTOR
        ):
            return matches, None
        if not matches:
            return _path_only_reapplications(replay, key)
        inherited, fault = _tree_of(self.graph, boundary, self.trees)
        if inherited != self.tree:
            return matches, fault
        return self._repeated_content(matches, replay, key)

    def _repeated_content(
        self, matches: tuple[str, ...], replay: _ReplayEvidence, key: str
    ) -> tuple[tuple[str, ...], Fault | None]:
        """Keep exact repeated changes before considering bounded path histories."""
        repeated, fault = _reapplications(matches, self.repeats)
        if repeated or fault is not None:
            return repeated, fault
        return _split_reapplications(replay, key)


def _path_only_reapplications(
    replay: _ReplayEvidence, key: str
) -> tuple[tuple[str, ...], Fault | None]:
    """Use scanned paths when no tree matches; the prefix clause owns absent scans."""
    if key not in replay.prefixes:
        return (), None
    return _split_reapplications(replay, key)


def _split_reapplications(
    replay: _ReplayEvidence, key: str
) -> tuple[tuple[str, ...], Fault | None]:
    """Refuse matching content whose intervening history is not a simple edit."""
    if replay.landing is None:
        return (), Fault("landing changes unavailable", "graph_read_failed")
    prefixes = replay.prefixes.get(key)
    commits = replay.contents[key].commits
    if prefixes is None or len(prefixes) != len(commits):
        return (), Fault("restoration prefix changes unavailable", "graph_read_failed")
    unsafe = _ambiguous_matches(commits, prefixes, replay.landing)
    return unsafe, None


def _landing_comparison(
    graph: WheresatGraph, landing: cabc.Mapping[str, PathChange] | None
) -> cabc.Callable[[str], tuple[bool, Fault | None]]:
    """Share each matching commit's comparison across this run's replay ranges."""

    @functools.cache
    def repeats_landing(commit: str) -> tuple[bool, Fault | None]:
        """Distinguish a repeated landed path change from a temporary edit."""
        if landing is None:
            return False, Fault("landing changes unavailable", "graph_read_failed")
        changes, failure = ask(
            f"cannot read the changes {commit} introduces",
            functools.partial(graph.changed_paths, f"{commit}^", commit),
        )
        if changes is None:
            return False, failure
        return any(
            landing.get(path) == change for path, change in changes.items()
        ), None

    return repeats_landing


def _reapplications(
    matches: tuple[str, ...],
    repeats: cabc.Callable[[str], tuple[bool, Fault | None]],
) -> tuple[tuple[str, ...], Fault | None]:
    """Keep only genuine reapplications when the boundary already held the tree."""
    repeated: list[str] = []
    for commit in matches:
        applies, fault = repeats(commit)
        if fault is not None:
            return (), fault
        if applies:
            repeated.append(commit)
    return tuple(repeated), None


def _twins(
    graph: WheresatGraph,
    tree: str,
    commits: tuple[str, ...],
    trees: dict[str, str],
) -> tuple[tuple[str, ...], Fault | None]:
    """Return the commits that apply ``tree``, or why the comparison stopped.

    Sitting at a tree is not the same as applying it. A commit whose tree is
    its parent's as well changes nothing, so a replay drops it rather than
    applying it, and the content it happens to sit at is not applied a second
    time by it: a range that holds landed content only in such a commit does
    not hold work the target has already taken. The second question is put
    only about the commits that sit at the tree, so a range holding none of
    them costs no lookup beyond the trees it already reads.

    The first tree the repository will not read abandons the whole range: a
    comparison that stopped part way is not a comparison that found nothing,
    so the range is left without an answer rather than answered from the half
    of it that was read.

    Returns
    -------
    tuple[tuple[str, ...], Fault | None]
        The commits applying the tree, oldest first, and no fault — or no
        commits and the fault the comparison stopped on.

    """
    found: list[str] = []
    for commit in commits:
        answer, fault = _tree_of(graph, commit, trees)
        if fault is not None:
            return (), fault
        if answer != tree:
            continue
        applied, fault = _applies_a_change(graph, commit, trees)
        if fault is not None:
            return (), fault
        if applied:
            found.append(commit)
    return tuple(found), None


def _applies_a_change(
    graph: WheresatGraph,
    commit: str,
    trees: dict[str, str],
) -> tuple[bool, Fault | None]:
    """Return whether ``commit`` changes anything against its first parent.

    The question is Git's own notion of what a commit applies: the difference
    between its tree and its first parent's, which is the patch a replay of it
    would apply. A commit whose parent is a root asks about a revision the
    repository will not resolve, and that is a fault rather than an answer:
    the comparison is left unmade rather than read as a commit that applies
    nothing, because a question that could not be put is not a clean answer.

    Returns
    -------
    tuple[bool, Fault | None]
        Whether the commit applies a change, and no fault — or no answer and
        the fault the repository would not give one.

    """
    mine, fault = _tree_of(graph, commit, trees)
    if fault is not None:
        return False, fault
    theirs, fault = _tree_of(graph, f"{commit}^", trees)
    if fault is not None:
        return False, fault
    return mine != theirs, None


def _tree_of(
    graph: WheresatGraph,
    commit: str,
    trees: dict[str, str],
) -> tuple[str, Fault | None]:
    """Read and cache a tree, preserving an explicit fault when it is unavailable."""
    if commit in trees:
        return trees[commit], None
    question = f"cannot read the tree of {commit}"
    answer, fault = ask(question, functools.partial(graph.tree_of, commit))
    if answer is None:
        return "", fault if fault is not None else Fault(question, "graph_read_failed")
    trees[commit] = answer
    return answer, None


def _child_history(context: CollectionContext) -> tuple[CommitRange, Fault | None]:
    """Return the child's whole history, oldest first, or why it was not listed."""
    answer, fault = ask(
        f"cannot list the history of {context.request.child_tip}",
        functools.partial(context.graph.history, context.request.child_tip),
    )
    return CommitRange(tuple(answer or ())), fault


def _empty_facts(context: CollectionContext, evidence: CollectedEvidence) -> GraphFacts:
    """Return the fact set of a run whose child history could not be listed.

    Every question that could have been asked is left unanswered rather than
    answered against a history the run could not read, so no gate can pass on a
    partition the report would then have to describe from nothing.

    Returns
    -------
    GraphFacts
        The facts a run whose child history is unknown can honestly claim: the
        parent head, the integration commit, and the recorded-from commit, with
        every answer that depends on the child's history left absent.

    """
    return GraphFacts(
        parent_head=evidence.parent_head.commit if evidence.parent_head else None,
        landed=_landed(context),
        ancestry={},
        range_contents={},
        range_minus_parent={},
        landed_twins={},
        child_history=CommitRange(()),
        cumulative_patch={},
        landed_patch=None,
        recorded_target=evidence.recorded_target,
        record_recorded_from=evidence.recorded_from,
    )


def _ancestry_pairs(
    context: CollectionContext, evidence: CollectedEvidence
) -> tuple[_AncestryQuestion, ...]:
    """Return every ordered ancestry question the gates will read.

    One pair per candidate is asked against the child tip, because every
    candidate must lie on the child's history. The parent head and the
    integration commit are asked about only when the run recovered them, and
    the integration commit is only asked about a candidate a stack record named,
    because gate 8's second clause is about a record's claim.

    A question about a candidate carries that candidate's strongest evidence
    tier, so a failed query for an inferred candidate cannot displace an
    attested boundary. Questions about shared landing state and the recorded
    commit carry no tier and stay conservative.

    Returns
    -------
    tuple[_AncestryQuestion, ...]
        Ordered questions, deduplicated with the first occurrence kept so the
        report's reasons read in the order they arose.

    """
    child_tip = context.request.child_tip
    tiered = _tiered_commits(evidence)
    questions = [_AncestryQuestion(commit, child_tip, tier) for commit, tier in tiered]
    questions.extend(_parent_head_questions(evidence, tiered))
    questions.extend(_shared_ancestry_questions(context, evidence, tiered))
    return _deduplicated_questions(questions)


def _parent_head_questions(
    evidence: CollectedEvidence,
    tiered: cabc.Sequence[tuple[str, EvidenceTier]],
) -> tuple[_AncestryQuestion, ...]:
    """Return each candidate's question against the recovered parent head."""
    if evidence.parent_head is None:
        return ()
    head = evidence.parent_head.commit
    return tuple(_AncestryQuestion(commit, head, tier) for commit, tier in tiered)


def _shared_ancestry_questions(
    context: CollectionContext,
    evidence: CollectedEvidence,
    tiered: cabc.Sequence[tuple[str, EvidenceTier]],
) -> tuple[_AncestryQuestion, ...]:
    """Return landing and recorded-from questions, which carry no candidate tier."""
    questions: list[_AncestryQuestion] = []
    landed = _landed(context)
    if landed is not None:
        questions.append(_AncestryQuestion(landed, context.request.target))
        tier_by_commit = dict(tiered)
        questions.extend(
            _AncestryQuestion(one.commit, landed, tier_by_commit[one.commit])
            for one in evidence.candidates
            if is_record_kind(one.kind)
        )
    child_tip = context.request.child_tip
    if evidence.recorded_from is not None and evidence.recorded_from != child_tip:
        questions.append(_AncestryQuestion(evidence.recorded_from, child_tip))
    return tuple(questions)


def _deduplicated_questions(
    questions: cabc.Sequence[_AncestryQuestion],
) -> tuple[_AncestryQuestion, ...]:
    """Return questions in order, keeping the first position of each pair.

    A pair can be both a candidate's question and a shared landing or
    recorded-from question. When any use is shared, the pair carries no
    candidate tier, so a shared failure remains conservative rather than
    inheriting the tier of whichever candidate happened to be listed first.

    Returns
    -------
    tuple[_AncestryQuestion, ...]
        The deduplicated questions, with any pair shared by an untiered use
        kept untiered at its first position.
    """
    unique: list[_AncestryQuestion] = []
    positions: dict[tuple[str, str], int] = {}
    for question in questions:
        pair = (question.left, question.right)
        if pair not in positions:
            positions[pair] = len(unique)
            unique.append(question)
        elif question.tier is None:
            unique[positions[pair]] = _AncestryQuestion(question.left, question.right)
    return tuple(unique)


def _tiered_commits(
    evidence: CollectedEvidence,
) -> tuple[tuple[str, EvidenceTier], ...]:
    """Return each distinct candidate commit and the strongest tier naming it.

    A commit named by several candidate kinds carries the strongest tier among
    them, because a merge-listing fault on that commit could have carried the
    strongest evidence any of its candidates supplied.

    Returns
    -------
    tuple[tuple[str, EvidenceTier], ...]
        Each distinct candidate commit and its strongest evidence tier, in
        evidence order.
    """
    kinds: dict[str, list[EvidenceKind]] = {}
    for one in evidence.candidates:
        kinds.setdefault(one.commit, []).append(one.kind)
    return tuple((commit, strongest_tier(found)) for commit, found in kinds.items())


def _subtraction(context: CollectionContext, evidence: CollectedEvidence) -> str | None:
    """Return the parent head to subtract from a replay range, when there is one.

    Gate 7 compares the replay range against the parent's history, so the
    subtraction is only worth asking for when the run recovered both a parent
    head and the integration commit the child was cut from.

    Returns
    -------
    str | None
        The commit to subtract, or ``None`` when gate 7 has no question to ask.

    """
    if evidence.parent_head is None or _landed(context) is None:
        return None
    return evidence.parent_head.commit


def _landed(context: CollectionContext) -> str | None:
    """Return the parent's integration commit, when one was resolved."""
    return context.parent.landed if context.parent is not None else None
