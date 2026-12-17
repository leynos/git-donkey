"""What a ``git donkey`` birth records, and the base and trunk it resolves.

A new branch is created from a base, and a base that is not the trunk is
recorded as the branch's stack parent. This module owns the questions that
decide whether a record is written at all: which local ref is the trunk, what
branch the remote's ``HEAD`` alias names, what commit a base resolved to, and
whether that base and trunk are the pair a record should describe. The worktree
creation and the record write stay in :mod:`git_donkey.donkey` and
:mod:`git_donkey.donkey_worktrees`; this module answers and returns, opening no
worktree and writing no ref.

An unknown trunk, a base that resolves to nothing, and a base the record cannot
name are all the same answer here — no record — because a branch that goes
unrecorded is one :mod:`git_donkey.wheresat` already knows how to answer for
from the surviving evidence. Nothing in this module reports such a state as an
error: the creation step is what refuses a base Git will not accept.
"""

from __future__ import annotations

from git import GitCommandError
from git.exc import BadName

from git_donkey import (
    donkey_worktrees,
    helpers,
    stack_record_git,
    stack_records,
    stack_writes,
)
from git_donkey.donkey_context import _Base, _DonkeyContext, _Trunk


def _local_trunk(
    context: _DonkeyContext,
    *,
    default_branch: str,
) -> _Trunk | None:
    """Return the trunk from local refs only, or ``None`` when it is unknown.

    No remote is contacted. The default branch arrives from the advertised
    default when the workflow selected the base itself, and from the remote's
    own ``HEAD`` alias otherwise, so that a branch created by an explicit base
    costs no network beyond the fetch every run already performs.

    Whether a base *is* the trunk is not decided here: a base named for the
    default branch still goes to the comparison, because a local branch and the
    remote-tracking ref of one name are two refs that can disagree.

    An unknown trunk is not an error. It is the absence of the comparison that
    decides whether a branch is stacked, and an unverifiable record is worse
    than no record, so the branch is still created and simply goes unrecorded.
    The same is true of a trunk whose commit will not resolve: a repository
    this cannot reason about is not one to write evidence about.

    Parameters
    ----------
    context : _DonkeyContext
        Resolved repository state, including the repository holding the trunk.
    default_branch : str
        Name of the branch that would be the trunk, as discovered or as the
        remote's ``HEAD`` alias names it.

    Returns
    -------
    _Trunk | None
        The trunk and its commit, or ``None`` when either is unknown.

    """
    if not default_branch:
        return None
    trunk_ref = f"refs/remotes/{context.remote}/{default_branch}"
    if not helpers._ref_exists(context.repo_home, trunk_ref):
        return None
    try:
        return _Trunk(ref=trunk_ref, commit=context.repo_home.commit(trunk_ref).hexsha)
    except (BadName, GitCommandError, ValueError):
        # GitPython reports an unresolvable revision as any of the three, and a
        # ref that resolves to something that is not a commit is one this
        # cannot reason about either.
        return None


def _remote_head_alias(context: _DonkeyContext) -> str:
    """Return the branch the remote's own ``HEAD`` alias names, if any.

    This is a local symbolic ref, never a query, and it can be stale: the plan
    records that ``git donkey`` deliberately does not trust it in place of the
    advertised default, and the explicit-base path deliberately avoids the
    advertised default so that a remote which advertises nothing is still
    usable. A stale alias costs nothing here: the only question asked of it is
    whether the base a caller named is the branch the remote treats as its
    default, and the range comparison is what decides the rest.

    ``--short`` renders the target as ``<remote>/<branch>``, so the remote
    prefix is removed rather than the branch name being split off after the
    first slash: a branch may itself contain slashes, as ``feature/deep`` does,
    and only the leading ``<remote>/`` is known to be a separator.

    Parameters
    ----------
    context : _DonkeyContext
        Resolved repository state, including the remote whose ``HEAD`` alias
        is read.

    Returns
    -------
    str
        The default branch name, or the empty string when the repository has no
        alias to read.

    """
    prefix = f"{context.remote}/"
    try:
        target = context.repo_home.git.symbolic_ref(
            "--short", f"refs/remotes/{context.remote}/HEAD"
        ).strip()
    except GitCommandError:
        # No alias: a clone that never had one, or a remote added by hand.
        return ""
    if not target.startswith(prefix):
        # The alias names a branch of some other remote, which this context is
        # in no position to compare a base against.
        return ""
    return target.removeprefix(prefix)


def _resolve_base(context: _DonkeyContext, base_branch: str) -> _Base:
    """Return the base as this run resolves it, with whether it names a branch.

    A bare local branch, a ``refs/heads/`` value, or a bare name that only the
    principal remote has, names a branch; every other form — a tag, another
    ``refs/`` namespace, an object ID, or a revision expression — resolves to a
    commit without naming a branch. The distinction is what tells a record's
    stack parent, which must be a branch, from a base that creates a worktree
    but describes no parent.

    A bare name the principal remote has is a branch because worktree creation
    makes it one: it creates the local tracking branch before the worktree
    exists, which is the reuse behaviour ``git donkey`` has always had. The
    classification here has to match that, or a branch cut from a remote-only
    base would be a qualifying non-trunk birth that goes unrecorded.

    Parameters
    ----------
    context : _DonkeyContext
        Resolved repository state.
    base_branch : str
        Base the new branch's base was selected by, in whatever form it was
        given.

    Returns
    -------
    _Base
        The base's ref, the commit it resolved to, and whether it names a
        branch.

    """
    is_branch = base_branch.startswith("refs/heads/") or (
        not base_branch.startswith("refs/")
        and (
            helpers._local_branch_exists(context.repo_home, base_branch)
            or helpers._remote_branch_exists(
                context.repo_home, context.remote, base_branch
            )
        )
    )
    return _Base(
        ref=base_branch,
        commit=_base_commit(context, base_branch),
        is_branch=is_branch,
    )


def _base_commit(context: _DonkeyContext, base_branch: str) -> str | None:
    """Return the commit ``base_branch`` resolves to, or ``None`` when it does not.

    The base may be any form the parent contract accepts — a local branch, a
    remote-qualified branch, a canonical ref, a tag, an object ID, or a
    revision expression such as ``origin/main~1`` — so it is resolved through
    the same helper the worktree creation uses, in the calling checkout, which
    is where a revision expression like ``HEAD~1`` means what the caller
    means. A name Git cannot resolve to a commit is not a start point this can
    freeze, and it is not this function's job to report it: the worktree
    creation that follows refuses it in Git's own words rather than in a
    traceback from a revision lookup.

    Parameters
    ----------
    context : _DonkeyContext
        Resolved repository state.
    base_branch : str
        Base the new branch's base was selected by, in whatever form it was
        given.

    Returns
    -------
    str | None
        The commit the base resolves to, or ``None`` when Git cannot resolve
        it to one.

    """
    # The base is frozen through the same precedence the worktree creation
    # validates it by. A bare name that is a local branch is that branch, even
    # when a tag of the same name exists, because Git's own short-name
    # resolution would otherwise select the tag and start the branch at a
    # commit the user did not mean. A bare name that is no local branch but is
    # on the principal remote is that remote-tracking ref for the same reason:
    # generic resolution would select a same-named tag first, and the worktree
    # creation localizes such a base into a branch before the worktree exists.
    # A bare name that is neither of those falls through to the general
    # revision resolution, which is how a tag, an object ID, a revision
    # expression, or a fully qualified ref is named. A revision expression
    # such as ``release~1`` must not be rewritten to
    # ``refs/heads/release~1`` just because a local branch ``release`` exists:
    # that is a revision of the branch, not the branch, and Git resolves the
    # expression through its tag-first order.
    if not base_branch.startswith("refs/"):
        resolved = _branch_precedence_commit(context, base_branch)
        if resolved is not None:
            return resolved
    return helpers._resolve_commit(context.caller_repo, base_branch)


def _branch_precedence_commit(
    context: _DonkeyContext,
    base_branch: str,
) -> str | None:
    """Return the commit an existing local or principal-remote branch names.

    The local branch is tried first, so a local name keeps its own meaning
    even when the remote has a branch of the same name. A principal-remote
    branch is tried next, before generic revision resolution can select a
    same-named tag, and before the base is reported as unresolvable. A name
    that exists as neither branch is left to the caller's general resolution,
    because it may be a tag, an object ID or a revision expression, and
    resolving an expression as ``refs/heads/<expression>`` would read it as a
    different commit than Git's own order does.

    Returns
    -------
    str | None
        The commit the local branch or the remote-tracking ref names, or
        ``None`` when neither exists.

    """
    if helpers._local_branch_exists(context.repo_home, base_branch):
        return helpers._resolve_commit(context.caller_repo, f"refs/heads/{base_branch}")
    if helpers._remote_branch_exists(context.repo_home, context.remote, base_branch):
        return helpers._resolve_commit(
            context.caller_repo, f"refs/remotes/{context.remote}/{base_branch}"
        )
    return None


def _stack_context(
    context: _DonkeyContext,
    *,
    trunk: _Trunk | None,
    base: _Base,
) -> donkey_worktrees._StackContext | None:
    """Return what to record for a branch created from ``base``.

    A branch created at the trunk commit is not stacked (INV-11), so it is not
    recorded and no writer is constructed for it. A base that resolved to no
    commit at all is not recorded either: there is no start point to compare
    against the trunk, and the creation step is about to refuse the name.
    Every other base whose ref the record can name is the parent it stores; a
    base that is not a valid ref component — a tag, an object ID, or a revision
    expression — creates the branch but describes no stack parent, because the
    record's parent grammar is the branch grammar.

    Parameters
    ----------
    context : _DonkeyContext
        Resolved repository state, including the repository the record is
        written to.
    trunk : _Trunk | None
        The resolved trunk, or ``None`` when it could not be resolved.
    base : _Base
        The base as this run resolved it, frozen before the worktree exists.

    Returns
    -------
    donkey_worktrees._StackContext | None
        The record to write, or ``None`` when the branch is not stacked.

    """
    if trunk is None or base.commit is None:
        return None
    # A parent the record can name is a branch, and a base need not be one: an
    # explicit base may be a tag, an object ID, or a revision expression such
    # as ``HEAD~1``, none of which is a valid ref component. Such a base still
    # creates the branch from the commit it resolved to; what it cannot do is
    # describe a stack parent, because the record's parent grammar is the
    # branch grammar. Recording it would fail the record's own round trip and
    # turn a working creation into a reported refusal.
    if not base.is_branch:
        return None
    if stack_record_git.ref_component_rejection(base.ref) is not None:
        return None
    if not stack_records.should_record(base.ref, base.commit, trunk.ref, trunk.commit):
        return None
    return donkey_worktrees._StackContext(
        parent=base.ref,
        writer=stack_writes.GitStackRecordWriter(context.repo_home),
    )
