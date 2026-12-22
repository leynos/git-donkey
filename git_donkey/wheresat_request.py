"""Resolve what ``git wheresat`` was asked into immutable object IDs.

The domain request is read without command-line spelling, and the names it
carries are resolved here: the child branch, the replay target, and the parent
pull request. Resolution is where a run can fail before it has anything to
report, and a failure here is reported as a domain request error — a branch
that does not exist, a target that does not resolve, and a parent spelling
that is not ``OWNER/REPOSITORY#NUMBER`` are reported before there is any
evidence to assess, and the command adapter maps them to the wording of its
options. A question the repository cannot answer is never quietly widened into
a weaker one, which is why the target defaults to the branch the principal
remote's own ``HEAD`` names rather than to a local guess.

Target resolution also captures an opaque ref observation before reading its
commit. That observation is carried into collection so a changed reflog cannot
corroborate a merge base from another target state. A snapshot failure is
retained for the derived source, while the other evidence remains assessable.

Nothing here writes anything, and no question is put twice:
:func:`resolve` asks each one once and hands the run the question every later
phase reads, so the answer the gates weigh is the one the run set out to ask
(:mod:`git_donkey.wheresat`). The request type lives here because it *is* what
was asked, without the adapter's option names.
"""

from __future__ import annotations

import dataclasses
import typing as typ

from git_donkey import stack_records, wheresat_records
from git_donkey.wheresat_errors import (
    DefaultBranchError,
    DetachedHeadError,
    InvalidBranchNameError,
    InvalidRemoteNameError,
    NoRemoteError,
    ParentSyntaxError,
    RevisionUnnameableError,
    RevisionUnresolvedError,
    WheresatGraphError,
)

if typ.TYPE_CHECKING:
    from git_donkey.stack_record_ports import RefName
    from git_donkey.wheresat_ports import WheresatCheckout, WheresatGraph


@dataclasses.dataclass(frozen=True, slots=True)
class ResolutionRequest:
    """The names and replay choices a run was asked to resolve.

    This is the neutral domain form of a request: the command adapter
    translates its option spellings into these fields before resolution, so no
    option name appears in this module.

    Parameters
    ----------
    branch : str | None
        Child branch named by the request, or ``None`` to read the
        checked-out branch.
    target : str | None
        Replay target revision named by the request, or ``None`` to use the
        principal remote's default branch.
    parent : str | None
        Parent pull request spelling, or ``None`` when none was named.
    remote : str | None
        Remote whose default branch names the target when ``target`` is
        ``None``, or ``None`` to use the first configured remote.
    deep : bool
        Whether to compare the child's content with the target's.
    heuristic_window : int
        Number of the target's newest commits the deep comparison examines.
    offline : bool
        Whether the run must avoid every network access.

    """

    branch: str | None = None
    target: str | None = None
    parent: str | None = None
    remote: str | None = None
    deep: bool = False
    heuristic_window: int = 200
    offline: bool = False


def resolve(
    request: ResolutionRequest,
    graph: WheresatGraph,
    checkout: WheresatCheckout,
) -> tuple[wheresat_records.BoundaryRequest, RefName | None]:
    """Resolve the branch, the target, and the tip into the run's question.

    Resolution is where a run can fail before it has anything to report: a
    branch that does not exist, a target that does not resolve, and a parent
    that is not spelled ``OWNER/REPO#N`` are all answered here rather than by an
    assessment, because no evidence exists at this point to assess.

    Parameters
    ----------
    request : ResolutionRequest
        The neutral request, of which the parent, the depth, the window, and
        the offline flag are read here.
    graph : WheresatGraph
        Graph the branch, the target, and the remote's symbolic ref are read
        through.
    checkout : WheresatCheckout
        Port the checked-out branch and configured remotes are read through.

    Returns
    -------
    tuple[BoundaryRequest, RefName | None]
        The question every later phase reads, and the opaque ref identifier
        the target was read from when a ref named it.

    Raises
    ------
    WheresatRequestError
        If a name the request carries does not resolve, or if the default
        branch of the remote cannot be named locally.

    """
    branch, branch_ref = _branch(request, graph, checkout)
    target, target_ref, observation = _target(request, graph, checkout)
    # The tip is read from the branch's own ref rather than from the bare name,
    # because a bare name is resolved by Git's precedence rules: a tag, or a
    # file, that happens to carry the branch's name would answer for it. The
    # request names a branch, so only the branch's ref is asked.
    return (
        wheresat_records.BoundaryRequest(
            branch=branch,
            child_tip=object_id(graph, branch_ref, what=f"the branch {branch}"),
            target=target,
            target_observation=observation,
            parent=_named_parent(request),
            deep=request.deep,
            heuristic_window=request.heuristic_window,
            offline=request.offline,
        ),
        target_ref,
    )


def _branch(
    request: ResolutionRequest,
    graph: WheresatGraph,
    checkout: WheresatCheckout,
) -> tuple[str, RefName]:
    """Return the child branch and its local ref identifier.

    Parameters
    ----------
    request : ResolutionRequest
        What the run was asked, of which the branch is read.
    graph : WheresatGraph
        Graph the branch's ref path is built through.
    checkout : WheresatCheckout
        Port the checked-out branch is read from.

    Returns
    -------
    tuple[str, RefName]
        The branch name and its opaque local ref identifier.

    Raises
    ------
    DetachedHeadError
        If HEAD is detached and the request named no branch.
    InvalidBranchNameError
        If the branch named cannot be carried in a ref path.

    """
    if request.branch is not None:
        return _usable_branch(request.branch, graph)
    checked_out = checkout.checked_out_branch()
    if checked_out is None:
        raise DetachedHeadError
    return _usable_branch(checked_out, graph)


def _usable_branch(branch: str, graph: WheresatGraph) -> tuple[str, RefName]:
    """Return ``branch`` and its ref identifier when a record may be kept for it.

    The branch names the refs a record is written to and read from, and it
    reaches the command line of the Git commands those refs are written with.
    A value that begins with a dash, that carries the ``:`` a fetch refspec
    separates its halves with, or that is otherwise no ref path component would
    fail inside the collection phase, where the anchor ref is built. Asking the
    graph to name the branch's ref turns that into a request error reported
    before the run reads anything.

    Parameters
    ----------
    branch : str
        Branch name to validate.
    graph : WheresatGraph
        Graph whose ref path for the branch is built through.

    Returns
    -------
    tuple[str, RefName]
        ``branch`` and its opaque local ref identifier.

    Raises
    ------
    InvalidBranchNameError
        If ``branch`` would be unsafe in a ref path.

    """
    try:
        return branch, graph.local_branch_ref(branch)
    except ValueError as exc:
        raise InvalidBranchNameError(branch, str(exc)) from exc


def _target(
    request: ResolutionRequest,
    graph: WheresatGraph,
    checkout: WheresatCheckout,
) -> tuple[str, RefName | None, wheresat_records.RefObservation | None]:
    """Return the replay target and the ref it was read from, if any.

    A target named by the request is resolved as given. Without one the target
    is the branch the principal remote's own ``HEAD`` symbolic ref names, which
    is the default branch a clone last recorded and needs no network to read:
    a run that cannot name one is told to name the target rather than left to
    guess between a local ``main`` and the remote's idea of it.

    Parameters
    ----------
    request : ResolutionRequest
        What the run was asked, of which the target and the remote are read.
    graph : WheresatGraph
        Graph the target and the remote's symbolic ref are resolved through.
    checkout : WheresatCheckout
        Port the principal remote is read through when none was named.

    Returns
    -------
    tuple[str, RefName | None, RefObservation | None]
        The target as an immutable object ID, the opaque ref identifier it was
        resolved from, and that ref's pre-resolution observation. A fork-point question
        can only be asked about a ref, so a target that named none has no
        reflog to read.

    Raises
    ------
    WheresatRequestError
        If the named revision does not resolve, if Git cannot be asked which ref
        it names, or if no local ref records the remote's default branch.

    """
    if request.target is not None:
        what = f"the target {request.target}"
        ref = _ref_name(graph, request.target, what=what)
        observation = _observe_target(graph, ref)
        target = object_id(graph, request.target, what=what)
        return target, ref, observation
    remote = (
        request.remote if request.remote is not None else _principal_remote(checkout)
    )
    ref = _default_branch_ref(remote, graph)
    observation = _observe_target(graph, ref)
    target = object_id(graph, ref, what=f"the default branch of {remote!r}")
    return target, ref, observation


def _observe_target(
    graph: WheresatGraph, ref: RefName | None
) -> wheresat_records.RefObservation | None:
    """Observe before resolution, retaining read failures for the evidence rung."""
    if ref is None:
        return None
    try:
        return wheresat_records.RefObservation(graph.reflog_snapshot(ref))
    except WheresatGraphError as exc:
        return wheresat_records.RefObservation(None, str(exc))


def _principal_remote(checkout: WheresatCheckout) -> str:
    """Return the first configured remote, which is the principal one.

    Parameters
    ----------
    checkout : WheresatCheckout
        Port the configured remotes are read through.

    Returns
    -------
    str
        Name of the first remote the repository configures.

    Raises
    ------
    NoRemoteError
        If the repository configures no remote, because the default branch the
        target would default to cannot then be named at all.

    """
    remotes = checkout.configured_remotes()
    if not remotes:
        raise NoRemoteError
    return remotes[0]


def _default_branch_ref(remote: str, graph: WheresatGraph) -> RefName:
    """Return the ref identifier the default branch of ``remote`` is tracked at.

    Parameters
    ----------
    remote : str
        Name of the remote whose ``HEAD`` is read.
    graph : WheresatGraph
        Graph the remote's symbolic ref is read through and the ref alias is
        built through.

    Returns
    -------
    RefName
        The opaque identifier of the remote-tracking ref the remote's own
        symbolic ``HEAD`` names.

    Raises
    ------
    InvalidRemoteNameError
        If the remote name cannot be carried in a remote-tracking ref.
    DefaultBranchError
        If the remote-tracking ``HEAD`` is not a symbolic ref, which is the
        case for a remote that was never fetched from, or if Git cannot be
        asked. The question is put before there is any evidence to assess, so
        an unanswerable one is a configuration failure rather than an
        indeterminate result — and it is reported here rather than left to
        escape, because the run's handler catches only a request or usage
        failure and a graph fault would abort the command without its report.

    """
    try:
        alias = graph.remote_head_ref(remote)
    except ValueError as exc:
        raise InvalidRemoteNameError(remote, str(exc)) from exc
    try:
        ref = graph.symbolic_ref(alias)
    except WheresatGraphError as exc:
        raise DefaultBranchError(str(alias), remote, str(exc)) from exc
    if ref is None:
        raise DefaultBranchError(str(alias), remote)
    return ref


def _named_parent(
    request: ResolutionRequest,
) -> stack_records.PullRequestIdentity | None:
    """Return the parent pull request the request named, if it named one.

    The request records what the run set out to consult, and not what a forge
    answered: a run that named a parent pull request applies the gates about one
    whether or not the pull request could be read, so a parent that cannot be
    resolved withholds an answer instead of quietly widening the run. Nothing is
    recorded here: the ladder records one observation for every run, including
    the run that named no parent, so recording the request as well would report
    one question twice.

    Parameters
    ----------
    request : ResolutionRequest
        What the run was asked, of which the parent is read.

    Returns
    -------
    stack_records.PullRequestIdentity | None
        The pull request the request names, or ``None`` when no parent was
        named.

    Raises
    ------
    ParentSyntaxError
        If the parent is not spelled ``OWNER/REPOSITORY#NUMBER``.

    """
    if request.parent is None:
        return None
    identity = stack_records.parse_pull_request_identity(request.parent)
    if identity is None:
        raise ParentSyntaxError(request.parent)
    return identity


def object_id(graph: WheresatGraph, rev: str | RefName, *, what: str) -> str:
    """Return ``rev`` resolved to an object ID.

    Parameters
    ----------
    graph : WheresatGraph
        Graph the revision is resolved through.
    rev : str | RefName
        Revision, ref identifier, or object ID to resolve.
    what : str
        What the revision was for, phrased to read after a subject: the refusal
        names it so the operator knows which of the run's names did not resolve.

    Returns
    -------
    str
        The commit ``rev`` names.

    Raises
    ------
    RevisionUnresolvedError
        If the revision does not resolve, or if Git cannot be asked. The
        question is put before there is any evidence to assess, so an
        unanswerable one is a configuration failure rather than an
        indeterminate result.

    """
    try:
        return graph.resolve(rev)
    except WheresatGraphError as exc:
        raise RevisionUnresolvedError(what, str(exc)) from exc


def _ref_name(graph: WheresatGraph, rev: str, *, what: str) -> RefName | None:
    """Return the full ref path ``rev`` names, or ``None`` when it names none.

    Naming no ref is an answer rather than a fault — a revision that resolves to
    a commit without naming a ref simply has no reflog to read — so only a
    question Git cannot put is a failure here.

    Parameters
    ----------
    graph : WheresatGraph
        Graph the ref name is read through.
    rev : str
        Revision to look up, as the user spelled it: the target's revision
        value, which is a branch name or a ref path rather than the object ID it
        resolves to. The graph resolves the spelling itself, and the ref name it
        answers with is what the fork-point question is put about.
    what : str
        What the revision was for, phrased to read after a subject: the refusal
        names it so the operator knows which of the run's names Git could not
        be asked about.

    Returns
    -------
    RefName | None
        The opaque identifier of the ref ``rev`` names, or ``None`` when
        ``rev`` names none.

    Raises
    ------
    RevisionUnnameableError
        If Git cannot be asked. The ref name decides whether the fork-point
        question can be put at all, and it is read before there is any evidence
        to assess, so an unanswerable question is a configuration failure rather
        than an indeterminate result.

    """
    try:
        return graph.ref_name(rev)
    except WheresatGraphError as exc:
        raise RevisionUnnameableError(what, str(exc)) from exc
