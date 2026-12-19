"""Run ``git wheresat``: locate a branch's replay boundary and report it.

The command is five pieces in the procedure's order: resolve what the run was
asked to something immutable, ask the evidence rungs
(:mod:`git_donkey.wheresat_collect`), ask every graph question the gates will
read (:mod:`git_donkey.wheresat_facts`), weigh the answers
(:mod:`git_donkey.wheresat_policy`), and render what that made of them
(:mod:`git_donkey.wheresat_report`). Nothing here decides anything about a
boundary: the neutral names a run was asked for are resolved by
:mod:`git_donkey.wheresat_request`, and what is left here is the run itself —
the ladder, the assessment, the exit status, and the bounded observations — with
every judgement between them belonging to the piece that owns it.

A run also warns, without failing, when the worktree holding the child branch
has uncommitted changes or is stopped in the middle of a rebase, merge,
cherry-pick, revert, or bisect. That warning is about the command the report
prints rather than about the boundary: the command is safe to run in either
state and the replay it prints is not, so the state changes the report and
neither the verdict nor the exit status. Reading it is a read like any other
(INV-1), and failing to read it is warned about rather than hidden, because a
run that warns about nothing is read as a run with nothing to warn about.

The parent is identified and its head fetched before anything is assessed: the
parent the user named, or the one the child's pull requests lead to
(:mod:`git_donkey.wheresat_parents`), and then that pull request's head, brought
down into the command's own cache ref (:mod:`git_donkey.wheresat_parent_head`). A
question the ladder could not put, and a head it could not fetch, are carried as
faults and the run answers that it could not tell: the gates about a parent are
the gates that could have refused the boundary, so an unanswered one may not be
read as a boundary that stands (ADR-006).

Until a boundary is known to be one that no durable ref reaches, everything
here that touches the repository is a read. The three writes a run may make —
the parent's head the fetch caches, the ref a reported boundary needs when
nothing else reaches it, so that ``git gc`` cannot take the answer with the run
(INV-8), and the record ``--record`` refreshes (INV-7) — go through
:mod:`git_donkey.wheresat_writes` and the injected writers in
:mod:`git_donkey.wheresat_refs`, whose concrete adapter is built only on a write
path. The fetch is the one of the three a run makes without being asked, and it
is confined to the cache ref under the namespace INV-1 permits this command's
refs to occupy; the other two happen only when the run asks for them or when a
boundary would otherwise be collectable.

That order matters to INV-8 as well as to INV-1: the record write happens
before the boundary's reachability is checked, so a run whose own record now
names the boundary reports it as already durable rather than retaining it a
second time under an evidence ref.

The exit status follows the assessment rather than the run's plumbing: ``0``
when a boundary was established, ``1`` when complete evidence refused one, and
``3`` when a question the procedure asked could not be answered. ``2`` is
reserved for a run that could not start, or could not carry out what it was
asked to write — a branch or target that does not resolve, a malformed
``--parent``, a repository with no remote to name a default branch, or a
``--record`` whose expectation the anchor does not meet — and every one of
those paths still writes the JSON envelope when ``--json`` asked for one, so a
consumer never has to parse prose.

``--offline`` and ``--no-fetch`` are honoured rather than accepted: a run told
to stay offline consults no forge at all and one told not to fetch reasons from
a head a previous run cached, or reports that it has none. ``--limit`` bounds
the association search, and ``--heuristic-window`` bounds the deep comparison
``--deep`` asks for: how many of the target's newest commits a child is
compared against. A run without ``--deep`` puts no comparison question at all,
and the window a deep run's scan was cut short by is a warning on the report
rather than a fault, because what the comparison would have found is inferred
evidence and ``--deep`` may not change the verdict. ``--op-id`` is checked as
it is read, so a hostile id is refused before a run could write a ref built
from it.
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git_donkey import (
    observability,
    stack_record_ports,
    stack_store,
    stack_writes,
    wheresat_boundary_retention,
    wheresat_checkout,
    wheresat_collect,
    wheresat_environment,
    wheresat_facts,
    wheresat_heads,
    wheresat_output,
    wheresat_parent_head,
    wheresat_parents,
    wheresat_policy,
    wheresat_records,
    wheresat_refs,
    wheresat_remotes,
    wheresat_report,
    wheresat_request,
    wheresat_writes,
)
from git_donkey.wheresat_errors import (
    DefaultBranchError,
    DetachedHeadError,
    FailureClass,
    InvalidBranchNameError,
    InvalidRemoteNameError,
    NoRemoteError,
    ParentSyntaxError,
    RevisionUnresolvedError,
    WheresatGraphError,
    WheresatRequestError,
    WheresatUsageError,
)
from git_donkey.wheresat_graph import GitWheresatGraph

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git import Repo

    from git_donkey.stack_record_ports import RefName
    from git_donkey.wheresat_ports import (
        WheresatGitHub,
        WheresatGraph,
        WheresatRefWriter,
    )

__all__ = [
    "DEFAULT_OPTIONS",
    "WheresatDependencies",
    "WheresatOptions",
    "run_git_wheresat",
]
"""What this module's callers reach for: the run, and what it was asked."""


@dataclasses.dataclass(frozen=True, slots=True)
class WheresatOptions:
    """Every command-line input, before resolution to object IDs.

    ``--op-id`` is checked as it is read, ``--json`` prints the versioned
    envelope, and ``--record`` with ``--expected-old`` write the one record this
    command owns. ``--offline`` keeps the run from consulting any forge,
    ``--no-fetch`` keeps it from fetching the parent's head, and ``--limit``
    bounds the association search. ``--deep`` asks the comparison of the child
    against the target's content, and ``--heuristic-window`` is how many of the
    target's newest commits that comparison is bounded to: the flag is the
    cost control and the window is what the report states it scanned.

    """

    branch: str | None = None
    onto: str | None = None
    parent: str | None = None
    remote: str | None = None
    limit: int = 20
    heuristic_window: int = 200
    no_fetch: bool = False
    offline: bool = False
    deep: bool = False
    explain: bool = False
    json: bool = False
    op_id: str | None = None
    record: bool = False
    expected_old: str | None = None


DEFAULT_OPTIONS = WheresatOptions()
"""What every option defaults to, for the command line to spread.

Cyclopts reads the fields of :class:`WheresatOptions` off the signature of the
command-line wrapper, so the wrapper needs an instance to default to. It is
built here, beside the class, so a field added to one is visible in the other.
"""


def validate_op_id(options: WheresatOptions) -> None:
    """Refuse ``--op-id`` before anything is built from it.

    The id names a ref namespace, so a value that could escape it, nest inside
    another run's, or be read as another option is a usage error rather than
    something to discover while writing refs. Checking it here means the
    refusal happens before the run reads anything, and is reported the same way
    whether or not this milestone writes any ref at all.

    Parameters
    ----------
    options : WheresatOptions
        What the run was asked, of which ``--op-id`` is checked.

    Raises
    ------
    WheresatUsageError
        If ``--op-id`` was given and may not name a run's namespace.

    """
    if options.op_id is None:
        return
    try:
        wheresat_refs.validate_operation_id(options.op_id)
    except ValueError as exc:
        raise WheresatUsageError(str(exc)) from exc


def validate_record_options(options: WheresatOptions) -> None:
    """Refuse an expectation that no record write would consult.

    ``--expected-old`` names the value the anchor ref must still hold for the
    record to be replaced, so it is meaningless without ``--record``. Accepting
    it silently would let a user believe a record that this run never touches
    was protected by it, which is the one thing the option is for.

    Parameters
    ----------
    options : WheresatOptions
        What the run was asked, of which the record options are checked.

    Raises
    ------
    WheresatUsageError
        If ``--expected-old`` was given without ``--record``.

    """
    if options.expected_old is not None and not options.record:
        msg = (
            "--expected-old has no meaning without --record: it names the value "
            "the stack record must still hold for --record to replace it"
        )
        raise WheresatUsageError(msg)


_ASSESSMENT: typ.Final[observability.Operation] = "boundary_assessment"
"""Operation a completed assessment is recorded under."""

_PARENT_IDENTIFICATION: typ.Final[observability.Operation] = "parent_identification"
"""Operation the ladder's answer about the parent is recorded under."""

_COLLECTION: typ.Final[observability.Operation] = "evidence_collection"
"""Operation every collection rung's answer is recorded under."""

_ERROR_KINDS: typ.Final[cabc.Mapping[FailureClass, observability.ErrorKind]] = {
    "graph_read_failed": "git_command_error",
    "shallow_history": "shallow_history",
    "stack_record_malformed": "stack_record_malformed",
    "forge_read_failed": "github_api_error",
    "credential_unavailable": "credential_unavailable",
    "search_incomplete": "search_incomplete",
}
"""The recorder's label for each failure class the boundary search reports.

The domain names a failure class in its own vocabulary; this is the one place
it is turned into the recorder's, so the two sets are checked against each other
by the typechecker instead of by a comment.
"""

_VERDICT_OUTCOMES: typ.Final[cabc.Mapping[type, observability.Outcome]] = {
    wheresat_records.Established: "success",
    wheresat_records.Unresolved: "declined",
    wheresat_records.Indeterminate: "unavailable",
}
"""Bounded outcome each verdict is recorded as.

The verdict is an outcome of the run and not a failure of it: a refusal is a
legitimate answer about the evidence, which is why it is recorded as
``declined`` rather than as a failure, and only a question the repository could
not answer is recorded as ``unavailable``.
"""


@dataclasses.dataclass(frozen=True, slots=True)
class _Session:
    """What one run resolved before it asked its first question.

    ``parent_faults`` is what the run could not learn about its parent: a
    question the ladder could not put, or a head it could not fetch. They are
    beside the context rather than in it because no rung reads them — they are
    what the run reports in place of an answer.

    """

    options: WheresatOptions
    repo: Repo
    graph: WheresatGraph
    context: wheresat_collect.CollectionContext
    parent: wheresat_parents.ParentIdentification = dataclasses.field(
        default_factory=wheresat_parents.ParentIdentification
    )
    parent_faults: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class WheresatDependencies:
    """Replaceable collaborators injected at the command's boundary.

    Parameters
    ----------
    repo : git.Repo | None, optional
        Repository to read. The current directory's repository is used when it
        is omitted.
    graph : WheresatGraph | None, optional
        Read-only history questions. A Git-backed graph over ``repo`` is used
        when it is omitted.
    github : WheresatGitHub | None, optional
        Forge the run consults. ``None`` opens the real forge unless the run
        is offline.
    ref_writer : collections.abc.Callable[[Repo], WheresatRefWriter] | None, optional
        Factory for the ref writer used when a fetch or retention needs one.
        ``None`` uses the Git-backed writer.
    record_writer : collections.abc.Callable[
        [Repo], stack_record_ports.StackRecordRefresher
    ] | None, optional
        Factory for the record writer used when a recording run needs one.
        ``None`` uses the Git-backed writer.

    """

    repo: Repo | None = None
    graph: WheresatGraph | None = None
    github: WheresatGitHub | None = None
    ref_writer: cabc.Callable[[Repo], WheresatRefWriter] | None = None
    record_writer: (
        cabc.Callable[[Repo], stack_record_ports.StackRecordRefresher] | None
    ) = None


@dataclasses.dataclass(frozen=True, slots=True)
class _WriterFactories:
    """The write-seam factories one invocation resolved."""

    ref_writer: cabc.Callable[[Repo], WheresatRefWriter]
    record_writer: cabc.Callable[[Repo], stack_record_ports.StackRecordRefresher]


def run_git_wheresat(
    options: WheresatOptions,
    *,
    dependencies: WheresatDependencies | None = None,
) -> int:
    """Run the write-capable command and return its exit status.

    This entry point may fetch the identified parent's head into its durable
    cache ref, retain an unreachable boundary under a durable ref, and refresh
    the branch's stack record when asked. The ``--no-fetch`` flag suppresses
    the fetch and ``--record`` controls the record refresh; the retention ref
    is written only when no durable ref already reaches the boundary. Concrete
    writers are built only on the paths that need them and passed into the
    write unit.

    Parameters
    ----------
    options : WheresatOptions
        What the command line asked for.
    dependencies : WheresatDependencies | None, optional
        Replaceable collaborators for this invocation. ``None`` uses the
        command's own repository, graph, forge, and Git-backed writers.

    Returns
    -------
    int
        ``0`` when a boundary was established, ``1`` when the evidence refused
        one, ``2`` for a usage or environment error, and ``3`` when a question
        the procedure asked could not be answered.

    """
    selected = dependencies if dependencies is not None else WheresatDependencies()
    factories = _WriterFactories(
        ref_writer=selected.ref_writer or wheresat_refs.GitWheresatRefWriter,
        record_writer=(selected.record_writer or stack_writes.GitStackRecordWriter),
    )
    try:
        result = _perform(options, selected, factories)
    except WheresatRequestError as exc:
        return _failed(options, _usage_message(exc))
    except WheresatUsageError as exc:
        return _failed(options, wheresat_output.usage_failure_text(exc))
    _publish(options, result)
    return wheresat_report.EXIT_CODES[type(result.assessment)]


@dataclasses.dataclass(frozen=True, slots=True)
class _RunResult:
    """What a run that reached an assessment produced for the report."""

    session: _Session
    assessment: wheresat_records.Assessment
    caveats: tuple[str, ...]
    recorded: tuple[str, ...]


def _perform(
    options: WheresatOptions,
    dependencies: WheresatDependencies,
    factories: _WriterFactories,
) -> _RunResult:
    """Resolve, fetch, assess, and apply writes for one command invocation."""
    resolved = _resolve(options, dependencies)
    writer, fetched = _fetch_parent_head(
        options, resolved, writer_factory=factories.ref_writer
    )
    session = _session(options, resolved, fetched)
    _observe_parent(session.parent)
    assessment, caveats = _assess(session)
    assessment, recorded = _apply_writes(
        session, assessment, writer=writer, factories=factories
    )
    return _RunResult(
        session=session,
        assessment=assessment,
        caveats=caveats,
        recorded=recorded,
    )


def _fetch_parent_head(
    options: WheresatOptions,
    resolved: _Resolved,
    *,
    writer_factory: cabc.Callable[[Repo], WheresatRefWriter],
) -> tuple[WheresatRefWriter | None, wheresat_parent_head.ParentHeadFetch]:
    """Fetch the identified parent's head, building a writer only when needed."""
    if resolved.identified.parent is None:
        return None, wheresat_parent_head.ParentHeadFetch()
    writer = writer_factory(resolved.repo)
    remote = wheresat_remotes.named_remote(
        resolved.repo, resolved.identified.parent.head_repository
    )
    fetched = wheresat_parent_head.fetch_parent_head(
        writer,
        resolved.identified.parent,
        remote=remote,
        no_fetch=options.no_fetch,
    )
    return writer, fetched


def _publish(options: WheresatOptions, result: _RunResult) -> None:
    """Record the completed assessment and write its rendered report."""
    _observe(result.assessment)
    warnings = _warnings(result.session) + result.caveats + result.recorded
    wheresat_output.write_assessment(
        result.assessment,
        result.session.context.request,
        style=wheresat_output.OutputStyle(
            json_output=options.json,
            explain=options.explain,
        ),
        warnings=warnings,
    )


@dataclasses.dataclass(frozen=True, slots=True)
class _Resolved:
    """What resolution produced before the parent head was fetched."""

    options: WheresatOptions
    repo: Repo
    graph: WheresatGraph
    request: wheresat_records.BoundaryRequest
    target_ref: RefName | None
    records: stack_record_ports.StackRecordReader
    identified: wheresat_parents.ParentIdentification


def _resolve(options: WheresatOptions, dependencies: WheresatDependencies) -> _Resolved:
    """Resolve the question and identify the parent without writing."""
    validate_op_id(options)
    validate_record_options(options)
    repository = (
        dependencies.repo
        if dependencies.repo is not None
        else wheresat_environment.open_repository()
    )
    questions = (
        dependencies.graph
        if dependencies.graph is not None
        else GitWheresatGraph(repository, offline=options.offline)
    )
    request, target_ref = wheresat_request.resolve(
        _resolution_request(options),
        questions,
        wheresat_checkout.GitWheresatCheckout(repository),
    )
    records = stack_store.GitStackRecordReader(repository)
    identified = wheresat_parents.identify_parent(
        request,
        wheresat_parents.SearchBounds(
            limit=options.limit,
            repository=wheresat_remotes.principal_repository(repository),
        ),
        reads=wheresat_parents.LadderReads(
            graph=questions,
            records=records,
            opener=wheresat_environment.forge_opener(
                dependencies.github, offline=options.offline
            ),
        ),
    )
    return _Resolved(
        options=options,
        repo=repository,
        graph=questions,
        request=request,
        target_ref=target_ref,
        records=records,
        identified=identified,
    )


def _session(
    options: WheresatOptions,
    resolved: _Resolved,
    fetched: wheresat_parent_head.ParentHeadFetch,
) -> _Session:
    """Build what one run reads from resolved inputs and the fetched head."""
    return _Session(
        options=options,
        repo=resolved.repo,
        graph=resolved.graph,
        context=wheresat_collect.CollectionContext(
            request=resolved.request,
            target_ref=resolved.target_ref,
            parent=fetched.parent,
            parent_head=_head(fetched),
            graph=resolved.graph,
            records=resolved.records,
            shared_record=resolved.identified.shared_record,
        ),
        parent=resolved.identified,
        parent_faults=resolved.identified.faults + _faults_of(fetched),
    )


def _apply_writes(
    session: _Session,
    assessment: wheresat_records.Assessment,
    *,
    writer: WheresatRefWriter | None,
    factories: _WriterFactories,
) -> tuple[wheresat_records.Assessment, tuple[str, ...]]:
    """Apply the run's record and boundary-retention writes."""
    if session.options.record:
        active_writer = writer or factories.ref_writer(session.repo)
        writes = wheresat_writes.WheresatWrites(
            session.context,
            active_writer,
            factories.record_writer(session.repo),
        )
        recorded = writes.record(
            assessment,
            requested=True,
            expected=_expectation(session),
        )
        return writes.retain(assessment), recorded
    retention = wheresat_boundary_retention.inspect_retention(
        session.context, assessment
    )
    if not retention.writer_needed:
        return retention.assessment, ()
    active_writer = writer or factories.ref_writer(session.repo)
    return (
        wheresat_boundary_retention.retain_boundary(
            retention.assessment,
            context=session.context,
            writer=active_writer,
        ),
        (),
    )


def _head(
    fetched: wheresat_parent_head.ParentHeadFetch,
) -> wheresat_heads.ParentHead | None:
    """Return the parent head the gates read, or nothing when neither is in hand."""
    if fetched.parent is None:
        return None
    return wheresat_heads.ParentHead(fetched.parent.head_sha, ref=None)


def _faults_of(
    fetched: wheresat_parent_head.ParentHeadFetch,
) -> tuple[str, ...]:
    """Return the operator wording of a fetch fault, when it reported one."""
    if fetched.fault is None:
        return ()
    return (wheresat_output.parent_head_fault_text(fetched.fault),)


def _resolution_request(
    options: WheresatOptions,
) -> wheresat_request.ResolutionRequest:
    """Return the neutral domain request the command-line options describe."""
    return wheresat_request.ResolutionRequest(
        branch=options.branch,
        target=options.onto,
        parent=options.parent,
        remote=options.remote,
        deep=options.deep,
        heuristic_window=options.heuristic_window,
        offline=options.offline,
    )


def _usage_message(error: WheresatRequestError) -> str:
    """Return the command-line wording for a domain request error."""
    match error:
        case DetachedHeadError():
            return f"{error}; name one with --branch"
        case InvalidBranchNameError():
            return f"--branch cannot name a branch: {error.reason}"
        case InvalidRemoteNameError():
            return f"--remote cannot name a remote: {error.reason}"
        case NoRemoteError() | DefaultBranchError():
            return f"{error}; pass --onto to name the replay target"
        case ParentSyntaxError():
            return f"--parent must be OWNER/REPOSITORY#NUMBER, not {error.value!r}"
        case _:
            return str(error)


def _expectation(session: _Session) -> str | None:
    """Return ``--expected-old`` resolved, or ``None`` when none was given.

    The expectation is resolved here rather than by the write that compares it,
    because resolution is a question about the repository and belongs beside the
    other names the run resolves. A run that named no expectation resolves
    nothing, so the default path asks the repository no extra question.

    Returns
    -------
    str | None
        The commit ``--expected-old`` names, or ``None`` when the run named
        none.

    Raises
    ------
    WheresatUsageError
        If the expectation does not resolve.

    """
    expected = session.options.expected_old
    if expected is None:
        return None
    try:
        return wheresat_request.object_id(
            session.graph, expected, what=f"the expected old commit {expected!r}"
        )
    except RevisionUnresolvedError as exc:
        msg = f"--expected-old {expected!r} could not be resolved: {exc.detail}"
        raise WheresatUsageError(msg) from exc


def _assess(
    session: _Session,
) -> tuple[wheresat_records.Assessment, tuple[str, ...]]:
    """Return what the evidence makes of the boundary, faults included.

    The parent the run identified is handed to the assessment with the
    candidates, because the gates about a parent read it and the boundary it
    establishes depends on them. Every fault is applied at once — the ladder's,
    the fetch's, the collection's, and the facts' — because they are one thing
    to the reader: a question the procedure asked that nothing answered.

    What the collection warns about is returned beside the assessment rather
    than applied to it. A fault forces an indeterminate result, and a caveat
    is not one: the deep comparison's window reaching only so far says what the
    run did not look at, and a run cannot be made less able to answer by being
    told less about a question no verdict rests on.

    Returns
    -------
    tuple[wheresat_records.Assessment, tuple[str, ...]]
        The boundary the evidence establishes, or why none was, with a fault
        forcing an indeterminate result rather than a refusal; and what the run
        warns about the reach of its own evidence.

    """
    evidence = wheresat_collect.collect_evidence(session.context)
    _observe_collection(evidence.rung_outcomes)
    facts = wheresat_facts.assemble_facts(session.context, evidence)
    assessment = wheresat_policy.assess(
        session.context.request,
        evidence.candidates,
        facts.facts,
        session.context.parent,
    )
    return (
        wheresat_policy.apply_collection_faults(
            assessment,
            session.parent_faults + evidence.faults + facts.faults,
            capped=evidence.capped,
        ),
        evidence.warnings,
    )


def _observe(assessment: wheresat_records.Assessment) -> None:
    """Record the bounded observation for a completed assessment."""
    observability.get_recorder().record(
        observability.Observation(
            operation=_ASSESSMENT,
            outcome=_VERDICT_OUTCOMES[type(assessment)],
            verdict=wheresat_report.VERDICT_WORDS[type(assessment)],
        )
    )


def _observe_parent(identified: wheresat_parents.ParentIdentification) -> None:
    """Record the ladder's answer about the parent, once per walk."""
    error_kind = (
        _ERROR_KINDS[identified.error_kind]
        if identified.error_kind is not None
        else None
    )
    observability.get_recorder().record(
        observability.Observation(
            operation=_PARENT_IDENTIFICATION,
            outcome=identified.outcome,
            error_kind=error_kind,
        )
    )


def _observe_collection(
    outcomes: cabc.Sequence[wheresat_records.RungOutcome],
) -> None:
    """Record one bounded observation per collection rung, in the order asked."""
    recorder = observability.get_recorder()
    for rung in outcomes:
        error_kind = (
            _ERROR_KINDS[rung.error_kind] if rung.error_kind is not None else None
        )
        recorder.record(
            observability.Observation(
                operation=_COLLECTION,
                outcome=rung.outcome,
                error_kind=error_kind,
                evidence_tier=wheresat_records.TIERS[rung.kind].value,
            )
        )


def _warnings(session: _Session) -> tuple[str, ...]:
    """Return what the run warns about the worktree holding the child branch.

    The replay command the report prints is safe to read and unsafe to run
    over uncommitted changes or a stopped operation, so the answer is rendered
    as a warning on every verdict and changes neither the verdict nor the exit
    status. A state Git could not report is warned about rather than dropped:
    the state is not evidence about a boundary, so it cannot make the run
    indeterminate, but a run that warned about nothing would be read as a run
    with nothing to warn about.

    Returns
    -------
    tuple[str, ...]
        One warning per obstacle, or the warning naming the reason the
        worktree could not be read.

    """
    branch = session.context.request.branch
    try:
        state = session.graph.worktree_state(branch)
    except WheresatGraphError as exc:
        return wheresat_report.unknown_worktree_warning(branch, str(exc))
    return wheresat_report.worktree_warnings(branch, state)


def _failed(options: WheresatOptions, message: str) -> int:
    """Report a run that could not start, and return its exit status.

    The bounded observation is recorded before anything is written, so a
    consumer watching the recorder sees the failure even if writing the
    envelope itself fails. Only the label is recorded — never the message, the
    branch, the path, or any URL the refusal may name: the message is written
    to the envelope or standard error where a person reads it, and the record
    carries the bounded class of the refusal alone.

    Returns
    -------
    int
        Always the usage exit status. A run that fails here has no assessment,
        so it is the error envelope that is written when ``--json`` asked for
        one, and prose on standard error otherwise.

    """
    observability.get_recorder().record(
        observability.Observation(
            operation=_ASSESSMENT,
            outcome="failure",
            verdict=wheresat_report.ERROR_VERDICT,
            error_kind="usage_refusal",
        )
    )
    wheresat_output.write_failure(json_output=options.json, message=message)
    return wheresat_report.EXIT_USAGE
