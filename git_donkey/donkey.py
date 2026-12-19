"""Implement the git-donkey worktree workflow.

New branches default to the principal remote's default branch or, for a bare
collection without a remote, the anchor's HEAD.
Existing base checkouts are only updated when a pull mode is explicitly enabled.

Usage
-----
Run with::

    git-donkey feature/my-branch

Key utilities include worktree creation, base branch resolution, optional pull
helpers, and upstream tracking.
"""

from __future__ import annotations

import enum
import os
import typing as typ

from git import Repo

from git_donkey import (
    donkey_worktrees,
    fetch_refspec,
    helpers,
    incoming_outgoing_policy,
    layout,
    observability,
    remote_default,
    templates,
)
from git_donkey.donkey_birth import (
    _base_commit,
    _local_trunk,
    _remote_head_alias,
    _resolve_base,
    _stack_context,
)
from git_donkey.donkey_context import (
    _DEFAULT_PULL_OPTIONS,
    _Base,
    _DonkeyContext,
    _PullOptions,
    _record_event,
    _Trunk,
)
from git_donkey.donkey_pull import (
    _local_branch_for_base,
    _maybe_update_base_branch,
    _pull_mode,
    _pull_remote,
)
from git_donkey.helpers import _GIT_DONKEY_PREFIX as _GIT_DONKEY_PREFIX
from git_donkey.observability import Observation

if typ.TYPE_CHECKING:
    from pathlib import Path

type _PullMode = typ.Literal["--rebase", "--ff-only"]


__all__ = ["_base_commit", "_local_branch_for_base"]
"""Names re-exported for the unit suites that reach them through this module.

``_local_branch_for_base`` lives in :mod:`git_donkey.donkey_pull` and
``_base_commit`` in :mod:`git_donkey.donkey_birth`; their unit suites reach
them as ``donkey.<name>`` because that is where they were before the splits
that moved them. Naming them here keeps each re-export a deliberate interface
rather than an unused import.
"""


def _record_outcome(
    operation: observability.Operation,
    outcome: observability.Outcome,
    error_kind: observability.ErrorKind | None = None,
) -> None:
    """Record one observation of ``operation`` on the active recorder."""
    _record_event(
        Observation(operation=operation, outcome=outcome, error_kind=error_kind)
    )


def choose_base_branch(saved_cwd_branch: str, origin_arg: str) -> str:
    """Resolve an explicitly supplied base branch.

    Parameters
    ----------
    saved_cwd_branch : str
        The branch checked out in the current working directory.
    origin_arg : str
        The explicit base argument, or '.' for the current branch.

    Returns
    -------
    str
        The resolved explicit base branch. Implicit remote-default discovery
        is performed separately by the workflow.

    """
    if origin_arg == ".":
        return saved_cwd_branch
    return origin_arg


def _normalize_explicit_base(context: _DonkeyContext, base_branch: str) -> str:
    """Return the canonical remote-tracking ref a qualified base names.

    Resolution preserves the precedence every existing input relies on. A
    ``refs/`` value and a literal local branch name are used as written, and a
    configured ``<remote>/<branch>`` prefix is read as a remote-tracking ref
    only when that ref exists. Any other input is left for Git to resolve in
    the calling checkout.

    Parameters
    ----------
    context : _DonkeyContext
        Resolved repository state, including the repository whose remotes and
        refs decide the interpretation.
    base_branch : str
        The explicit base supplied on the command line, or the calling branch
        for ``.``.

    Returns
    -------
    str
        The canonical ``refs/remotes/<remote>/<branch>`` ref when the input
        names one, or ``base_branch`` unchanged.

    """
    if base_branch.startswith("refs/") or helpers._local_branch_exists(
        context.repo_home, base_branch
    ):
        return base_branch

    remote_names = helpers._configured_remote_names(context.repo_home)
    if incoming_outgoing_policy.remote_name_for_ref(remote_names, base_branch) is None:
        return base_branch

    canonical = f"refs/remotes/{base_branch}"
    if not helpers._ref_exists(context.repo_home, canonical):
        return base_branch
    return canonical


def _fetch_remote_default_ref(context: _DonkeyContext) -> tuple[str, str]:
    """Fetch the principal remote's advertised default branch.

    This is a command, not a query: it discovers the branch the remote's
    ``HEAD`` names and fetches it into that branch's fully qualified
    remote-tracking ref. Both steps live in :mod:`git_donkey.remote_default`,
    which `git plonk` resolves its completion history through as well.

    Parameters
    ----------
    context : _DonkeyContext
        Resolved repository state, including the repository and remote whose
        advertised default branch is fetched.

    Returns
    -------
    tuple[str, str]
        The advertised branch name, and the fully qualified remote-tracking ref
        it was fetched into.

    Raises
    ------
    SystemExit
        If the remote does not advertise a default branch, or if the branch it
        names cannot be fetched.

    """
    if context.remote is None:
        helpers._die(_GIT_DONKEY_PREFIX, "cannot discover a default without a remote")
    branch = remote_default.discover_default_branch(
        context.repo_home,
        context.remote,
        _GIT_DONKEY_PREFIX,
        missing_advice="specify a base branch explicitly",
    )
    return branch, remote_default.fetch_default_branch_ref(
        context.repo_home,
        context.remote,
        branch,
        _GIT_DONKEY_PREFIX,
    )


def _create_worktree(
    context: _DonkeyContext,
    *,
    branch_name: str,
    base: _Base,
    trunk: _Trunk | None,
) -> Path:
    """Create the worktree for ``branch_name`` and return where it was created.

    The target path is resolved once, here, and returned: the template overlay
    that follows this step acts on the directory this call created, and
    computing the path a second time in the caller would let the two disagree
    about where the worktree is.

    The stack record to write is decided here, from the resolved trunk and the
    base. Both travel with the request, so the commit the record names is the
    commit the worktree is started from, however the base moves in between.

    Parameters
    ----------
    context : _DonkeyContext
        Resolved repository state, including the root the new worktree is
        created under.
    branch_name : str
        Branch the new worktree checks out.
    base : _Base
        Ref the new branch is created from, and the commit it resolved to.
    trunk : _Trunk | None
        Trunk the base is compared against to decide whether a record is
        written, or ``None`` when the trunk could not be identified.

    Returns
    -------
    Path
        Directory the worktree was created at.

    Raises
    ------
    SystemExit
        Propagated from the creation step when the branch is already checked
        out elsewhere, the target path exists, or ``git worktree add`` fails.
    donkey_worktrees.StackRecordRefusalError
        Propagated when the branch was created but its stack record could not
        be written, which the step below records as the successful creation it
        was rather than as a worktree that was never made.

    """
    target_path = (context.worktrees_root / branch_name).resolve()
    request = donkey_worktrees._WorktreeRequest(
        branch_name=branch_name,
        base_branch=base.ref,
        base_commit=base.commit,
        target_path=target_path,
        stack=_stack_context(context, trunk=trunk, base=base),
    )
    _create_observed(context, request)
    return target_path


def _create_observed(
    context: _DonkeyContext,
    request: donkey_worktrees._WorktreeRequest,
) -> None:
    """Create the worktree ``request`` describes, recording the step's outcome.

    The creation is one observed span with three endings: success when the
    worktree and its record both exist; a success followed by a re-raise when
    the branch exists but its record does not, because the record write step
    has already reported that failure under its own operation; and a failure
    when Git refused the name, the path, or the command.

    Raises
    ------
    SystemExit
        Propagated when the branch is already checked out elsewhere, the
        target path exists, or ``git worktree add`` fails.
    donkey_worktrees.StackRecordRefusalError
        Propagated when the branch was created but its record was not.
    """
    worktree_context = donkey_worktrees._WorktreeContext(
        repo_home=context.repo_home,
        remote=context.remote,
        branch_to_worktree=context.branch_to_worktree,
        caller_repo=context.caller_repo,
    )
    _record_outcome("worktree_creation", "started")
    with observability.get_recorder().span("worktree_creation"):
        try:
            donkey_worktrees.create_worktree(
                context=worktree_context,
                request=request,
            )
        except donkey_worktrees.StackRecordRefusalError:
            # The branch and its worktree were created; the record was not, and
            # the write step has already recorded that failure under its own
            # operation. This step ends as the creation it was, because
            # reporting it as a failure would say the worktree was never made.
            _record_outcome("worktree_creation", "success")
            raise
        except SystemExit:
            # Creation reports conflicts and failed Git commands by exiting;
            # record that outcome and preserve the exit for the caller.
            _record_outcome("worktree_creation", "failure", "worktree_creation_error")
            raise
        _record_outcome("worktree_creation", "success")


def _resolve_layout(
    repo: Repo,
    stanzas: list[dict[str, object]],
) -> layout.RepositoryLayout:
    """Resolve the repository layout, exiting with a usage error on failure."""
    try:
        return layout.resolve_layout(repo, stanzas)
    except layout.LayoutError as exc:
        helpers._die(_GIT_DONKEY_PREFIX, str(exc), 2)


def _require_fetch_refspec(repo: Repo, remote: str) -> None:
    """Exit unless ``remote`` can track the branches its fetch updates."""
    try:
        refspecs = helpers._read_fetch_refspecs(repo, remote)
    except fetch_refspec.FetchRefspecError as exc:
        helpers._die(_GIT_DONKEY_PREFIX, str(exc), 2)
    refusal = fetch_refspec.refusal_message(remote, refspecs)
    if refusal is not None:
        helpers._die(_GIT_DONKEY_PREFIX, refusal, 2)


def _prepare_remote(repo_home: Repo) -> str | None:
    """Fetch configured collections and leave local-only anchors untouched."""
    if repo_home.bare and not repo_home.remotes:
        return None
    remote = helpers._first_remote_name(repo_home, _GIT_DONKEY_PREFIX)
    helpers._eprint(f"Using remote: {remote}")
    _require_fetch_refspec(repo_home, remote)
    helpers._fetch_remote(repo_home, remote, _GIT_DONKEY_PREFIX)
    return remote


def _load_donkey_context() -> tuple[_DonkeyContext, str]:
    """Load and return the git-donkey repository context and current branch."""
    repo_cwd = helpers._find_repo(_GIT_DONKEY_PREFIX)
    saved_cwd_branch = helpers._get_checked_out_branch_name(
        repo_cwd, _GIT_DONKEY_PREFIX
    )

    stanzas = helpers._parse_worktree_porcelain(repo_cwd)
    resolved = _resolve_layout(repo_cwd, stanzas)
    branch_to_worktree = helpers._branch_to_worktree_map(stanzas)

    # The anchor is the main worktree, or the bare repository when every
    # checkout is a linked worktree; Git runs worktree commands from either.
    os.chdir(resolved.anchor_dir)
    repo_home = Repo(resolved.anchor_dir)

    remote = _prepare_remote(repo_home)

    context = _DonkeyContext(
        repo_home=repo_home,
        remote=remote,
        branch_to_worktree=branch_to_worktree,
        worktrees_root=resolved.worktrees_root,
        caller_repo=repo_cwd,
    )
    return context, saved_cwd_branch


def _apply_template_overlay(context: _DonkeyContext, target_path: Path) -> bool:
    """Apply the repository's template overlay, returning False on failure.

    A missing overlay, or a repository whose template directory cannot be
    selected, is not a failure.

    Parameters
    ----------
    context : _DonkeyContext
        Resolved repository state, including the repository whose template
        directory is consulted.
    target_path : Path
        Filesystem path of the newly created worktree.

    Returns
    -------
    bool
        ``True`` when the overlay is absent, skipped, or applied; ``False``
        when applying it failed.

    """
    try:
        template_dir = templates.get_template_dir(context.repo_home)
    except ValueError as exc:
        _record_outcome("template_overlay", "unavailable", "selection_error")
        helpers._eprint(f"{_GIT_DONKEY_PREFIX}: {exc}")
        return True
    if template_dir is None:
        _record_outcome("template_overlay", "unavailable")
        return True

    _record_outcome("template_overlay", "started")
    helpers._eprint(f"Applying template overlay from: {template_dir}")
    try:
        templates.apply_template(
            template_dir,
            target_path,
            prefix=_GIT_DONKEY_PREFIX,
        )
    except OSError as e:
        _record_outcome("template_overlay", "failure", "os_error")
        helpers._eprint(
            f"{_GIT_DONKEY_PREFIX}: Error applying template overlay from "
            f"{template_dir}: {e}"
        )
        helpers._eprint(
            f"{_GIT_DONKEY_PREFIX}: Worktree created but template overlay failed"
        )
        return False
    _record_outcome("template_overlay", "success")
    return True


class _BaseSource(enum.Enum):
    """Where the workflow should look for the requested revision."""

    EXPLICIT = enum.auto()
    ANCHOR = enum.auto()
    REMOTE = enum.auto()


def _choose_base(origin_branch: str | None, remote: str | None) -> _BaseSource:
    """Choose the source before reading or fetching any candidate revision."""
    if origin_branch is not None:
        return _BaseSource.EXPLICIT
    return _BaseSource.ANCHOR if remote is None else _BaseSource.REMOTE


class AnchorHeadError(ValueError):
    """The local-only bare anchor no longer resolves to a commit."""


def _anchor_base(repo: Repo) -> str:
    """Resolve the bare anchor independently of a linked caller's HEAD.

    Returns
    -------
    str
        The symbolic ref or detached commit ID.

    Raises
    ------
    AnchorHeadError
        If the detached anchor cannot be resolved.
    """
    head = repo.head
    if not head.is_detached:
        return head.reference.path
    commit = helpers._resolve_commit(repo, "HEAD")
    if commit is None:
        msg = "cannot resolve bare HEAD; specify a base"
        raise AnchorHeadError(msg)
    return commit


def _resolve_local_start(
    context: _DonkeyContext,
    saved_cwd_branch: str,
    origin_branch: str | None,
) -> tuple[str, str]:
    """Read local refs for an explicit base or the bare anchor."""
    if origin_branch is None:
        return "", _anchor_base(context.repo_home)
    selected = choose_base_branch(saved_cwd_branch, origin_branch)
    trunk = _remote_head_alias(context) if context.remote is not None else ""
    return trunk, _normalize_explicit_base(context, selected)


_BASE_KINDS: dict[_BaseSource, observability.BaseKind] = {
    _BaseSource.EXPLICIT: "explicit",
    _BaseSource.REMOTE: "implicit_remote_default",
    _BaseSource.ANCHOR: "implicit_local_default",
}


def _prepare_start(
    context: _DonkeyContext, saved_cwd_branch: str, origin_branch: str | None
) -> tuple[str, str, _BaseSource]:
    """Discover and fetch a remote default or resolve the requested local start.

    Returns
    -------
    tuple[str, str, _BaseSource]
        Trunk, selected revision and its source.

    Raises
    ------
    SystemExit
        If discovery, fetching or anchor resolution fails.
    """
    source = _choose_base(origin_branch, context.remote)
    if source is _BaseSource.REMOTE:
        default_branch, base_branch = _fetch_remote_default_ref(context)
    else:
        try:
            default_branch, base_branch = _resolve_local_start(
                context, saved_cwd_branch, origin_branch
            )
        except AnchorHeadError as exc:
            helpers._die(_GIT_DONKEY_PREFIX, str(exc), 2)
    return default_branch, base_branch, source


def run_git_donkey(
    branch_name: str,
    origin_branch: str | None = None,
    *,
    no_pull: bool = False,
    options: _PullOptions = _DEFAULT_PULL_OPTIONS,
) -> int:
    """Run the git-donkey workflow.

    Parameters
    ----------
    branch_name : str
        Branch name for the new worktree.
    origin_branch : str | None
        Explicit base, or '.' for the CWD branch. A base may be a local
        branch name, a remote-qualified branch such as ``origin/main``, a tag,
        or any revision Git resolves to a commit. When omitted, use the
        fetched default branch on the first configured remote, or the bare
        HEAD without a remote.
    no_pull : bool
        Backwards-compatible explicit no-pull flag. Cannot be combined with
        an enabled pull option.
    options : _PullOptions
        Optional pull strategy. Pulling is disabled by default. An enabled
        strategy retains the confirmation prompt for a behind local base.

    Returns
    -------
    int
        The desired process exit code.

    Raises
    ------
    donkey_worktrees.StackRecordRefusalError
        If the branch and its worktree were created but the stack record could
        not be written. The template overlay is applied to the worktree before
        the refusal propagates, so the worktree left behind is set up as a
        successful run would have left it.

    """
    pull_mode = _pull_mode(options, no_pull=no_pull)
    context, saved_cwd_branch = _load_donkey_context()
    if pull_mode is not None:
        _pull_remote(context)
    default_branch, base_branch, source = _prepare_start(
        context, saved_cwd_branch, origin_branch
    )
    base_kind = _BASE_KINDS[source]

    _maybe_update_base_branch(
        context,
        base_branch=base_branch,
        pull_mode=pull_mode,
        base_kind=base_kind,
    )

    # The trunk and the base are both read after the update, so the comparison
    # that decides whether a branch is stacked is made from one state. The trunk
    # read before an update that moved the remote-tracking ref could name a
    # commit the base has already passed, and the base would then look stacked
    # against a trunk it is really level with.
    trunk = _local_trunk(context, default_branch=default_branch)
    # The base is resolved once, after the pull that may have moved it, and that
    # one commit is both the start point the worktree is created from and the
    # boundary its birth record keeps, so neither can name a commit the other
    # never saw. A base that resolves to nothing records nothing.
    base = _resolve_base(context, base_branch)

    context.worktrees_root.mkdir(parents=True, exist_ok=True)

    try:
        target_path = _create_worktree(
            context,
            branch_name=branch_name,
            base=base,
            trunk=trunk,
        )
    except donkey_worktrees.StackRecordRefusalError as refusal:
        # The branch and its worktree exist and only the record was refused. The
        # worktree is left on disk, so the configured template is applied to it
        # before the failure is re-raised; a retry of the same command would
        # otherwise be refused because the branch is already checked out. The
        # worktree creation itself failing says nothing exists to overlay.
        if refusal.worktree_path is not None:
            _apply_template_overlay(context, refusal.worktree_path)
        raise

    if not _apply_template_overlay(context, target_path):
        return 1

    print(f"🫏 Worktree created: {target_path}")
    return 0
