"""Updating a local base branch from its remote, once a run opts in.

``git donkey`` integrates remote changes into a local base only when a pull
option asks it to, and only after confirmation. This module owns that
workflow: the pull-mode option and its label, the ahead/behind count that
decides whether a prompt is owed, the local branch a selected base would
update, the update itself, and the bounded observations each step records.

The base a caller named need not be a branch — it may be a tag, another
remote's ref, an object ID, or a revision expression — and this module decides
which of those has a local branch an update could move. A base with no update
target skips both the prompt and the pull, which is a decision, not a
failure, and it is recorded as one.
"""

from __future__ import annotations

import typing as typ

from git import Git, GitCommandError, Repo

from git_donkey import helpers, incoming_outgoing_policy, observability
from git_donkey.donkey_context import (
    _DonkeyContext,
    _PullOptions,
    _record_event,
)
from git_donkey.helpers import _GIT_DONKEY_PREFIX
from git_donkey.observability import Observation

if typ.TYPE_CHECKING:
    from pathlib import Path

type _PullMode = typ.Literal["--rebase", "--ff-only"]


def _pull_mode_label(pull_mode: _PullMode | None) -> observability.PullModeLabel:
    """Return the bounded record label for an internal pull-mode flag."""
    match pull_mode:
        case "--rebase":
            return "rebase"
        case "--ff-only":
            return "ff_only"
        case None:
            return "none"


def _pull_mode(options: _PullOptions, *, no_pull: bool) -> _PullMode | None:
    """Validate the pull flags before repository discovery or mutation."""
    if sum((options.pull_rebase, options.pull_ff, no_pull)) > 1:
        _record_event(
            Observation(
                operation="pull_mode_selection", outcome="rejected", pull_mode="none"
            )
        )
        helpers._die(
            _GIT_DONKEY_PREFIX,
            "--pull-rebase, --pull-ff, and --no-pull are mutually exclusive",
            2,
        )
    if options.pull_rebase:
        _record_event(
            Observation(
                operation="pull_mode_selection", outcome="selected", pull_mode="rebase"
            )
        )
        return "--rebase"
    if options.pull_ff:
        _record_event(
            Observation(
                operation="pull_mode_selection", outcome="selected", pull_mode="ff_only"
            )
        )
        return "--ff-only"
    _record_event(
        Observation(
            operation="pull_mode_selection", outcome="not_requested", pull_mode="none"
        )
    )
    return None


def _pull_remote(context: _DonkeyContext) -> str:
    """Validate a requested pull before choosing or updating its base."""
    if context.remote is None:
        helpers._die(_GIT_DONKEY_PREFIX, "cannot pull without a remote", 2)
    return context.remote


def _pull_in_worktree(
    worktree_dir: Path,
    remote: str,
    branch: str,
    mode: _PullMode,
) -> None:
    """Pull the selected branch using an explicit integration strategy."""
    git = Git(str(worktree_dir))
    if mode == "--ff-only":
        # Override pull.rebase as well as pull.ff; never rebase or merge here.
        git.pull("--no-rebase", "--ff-only", remote, branch)
    else:
        git.pull("--rebase", remote, branch)


def _ahead_behind(repo: Repo, base: str, compare_ref: str) -> tuple[int, int]:
    """Return ahead and behind commit counts between two refs."""
    out = repo.git.rev_list("--left-right", "--count", f"{base}...{compare_ref}")
    ahead, behind = out.split()
    return int(ahead), int(behind)


def _local_branch_for_base(
    base_branch: str,
    *,
    remote: str,
    remote_names: typ.Iterable[str],
) -> str | None:
    """Return the local branch a selected base would update, if any.

    A base qualified by the principal remote names the branch of the same
    name, and a directly supplied local ref names its branch. Only one
    namespace is removed, so a branch whose own name contains
    ``refs/heads/`` keeps it. A canonical tag, another remote's ref, or
    another non-branch ``refs/`` value has no local update target.

    Parameters
    ----------
    base_branch : str
        The base as selected, which may be a branch name, a canonical
        remote-tracking ref, a tag, or another commit-ish.
    remote : str
        Principal remote whose tracking namespace may be stripped.
    remote_names : typing.Iterable[str]
        Configured remote names, used to find the remote that owns the base.
        A nested remote such as ``origin/fork`` owns ``origin/fork/main`` even
        though ``origin`` prefixes it.

    Returns
    -------
    str | None
        The local branch name to compare with its remote counterpart, or
        ``None`` when the base names no branch this command may update.

    """
    if not base_branch.startswith("refs/"):
        return base_branch
    if base_branch.startswith("refs/heads/"):
        return base_branch.removeprefix("refs/heads/")
    return _principal_remote_branch_for_base(
        base_branch,
        remote=remote,
        remote_names=remote_names,
    )


def _principal_remote_branch_for_base(
    base_branch: str,
    *,
    remote: str,
    remote_names: typ.Iterable[str],
) -> str | None:
    """Return the branch a principal-remote-tracking base names, if any."""
    if not base_branch.startswith("refs/remotes/"):
        return None
    owner = incoming_outgoing_policy.remote_name_for_ref(remote_names, base_branch)
    remote_prefix = f"refs/remotes/{remote}/"
    if owner != remote or not base_branch.startswith(remote_prefix):
        return None
    return base_branch.removeprefix(remote_prefix)


def _base_branch_behind_count(
    context: _DonkeyContext,
    *,
    base_branch: str,
    local_branch: str,
    prefix: str,
) -> int:
    """Return how many commits the base branch is behind its remote counterpart.

    A base that exists only locally has no remote counterpart to measure
    against, and a base with no local branch has nothing to update. Creating a
    tracking branch to measure the latter would leave behind a branch that no
    worktree holds and that this command cannot pull into.

    Parameters
    ----------
    context : _DonkeyContext
        Resolved repository state, including the repository and remote used to
        compare the base branch.
    base_branch : str
        The base as selected, used to resolve a commit when no branch exists.
    local_branch : str
        Local branch name to measure against its remote counterpart, after
        stripping a principal-remote prefix from ``base_branch``.
    prefix : str
        CLI name used for error messages.

    Returns
    -------
    int
        The number of commits the local base branch is behind its remote
        counterpart, or zero when there is nothing to compare: the base exists
        only locally, or only on the remote.

    Raises
    ------
    SystemExit
        If the base names neither a branch nor a commit Git can resolve.

    """
    if not helpers._remote_branch_exists(
        context.repo_home, context.remote, local_branch
    ):
        if helpers._local_branch_exists(context.repo_home, local_branch):
            return 0
        if helpers._resolve_commit(context.caller_repo, base_branch) is not None:
            return 0
        helpers._die(
            prefix,
            helpers._base_not_found_message(
                context.repo_home, base_branch, context.remote
            ),
            1,
        )

    if not helpers._local_branch_exists(context.repo_home, local_branch):
        return 0

    # Fully qualified refs, so a tag named like the branch cannot shadow it in
    # Git's ambiguous short-name resolution.
    _ahead, behind = _ahead_behind(
        context.repo_home,
        f"refs/heads/{local_branch}",
        f"refs/remotes/{context.remote}/{local_branch}",
    )
    return behind


def _update_base_branch_in_worktree(
    context: _DonkeyContext,
    *,
    base_branch: str,
    pull_mode: _PullMode,
    base_kind: observability.BaseKind,
) -> None:
    """Update only the worktree that actually holds the selected base branch."""
    remote = _pull_remote(context)
    label = _pull_mode_label(pull_mode)
    worktree = context.branch_to_worktree.get(base_branch)
    if worktree is None:
        _record_base_update(
            "failure", label, base_kind, error_kind="base_not_in_worktree"
        )
        helpers._die(
            _GIT_DONKEY_PREFIX,
            f"cannot pull '{base_branch}': it is not checked out in a worktree; "
            "check out that base explicitly or omit the pull option",
            1,
        )
    _record_base_update("started", label, base_kind)
    helpers._eprint(f"Updating existing worktree at: {worktree}")
    with observability.get_recorder().span("pull_execution"):
        try:
            _pull_in_worktree(worktree, remote, base_branch, pull_mode)
        except GitCommandError as exc:
            _record_base_update(
                "failure", label, base_kind, error_kind="git_command_error"
            )
            helpers._die(
                _GIT_DONKEY_PREFIX, f"update failed (pull {pull_mode}): {exc}", 1
            )
        _record_base_update("success", label, base_kind)


def _record_base_update(
    outcome: observability.Outcome,
    pull_mode: observability.PullModeLabel,
    base_kind: observability.BaseKind,
    *,
    error_kind: observability.ErrorKind | None = None,
) -> None:
    """Record one base-update observation on the active recorder."""
    _record_event(
        Observation(
            operation="base_update",
            outcome=outcome,
            pull_mode=pull_mode,
            base_kind=base_kind,
            error_kind=error_kind,
        )
    )


def _record_base_update_skip(
    *,
    pull_mode: _PullMode,
    base_kind: observability.BaseKind,
) -> None:
    """Record a base update skipped because there is nothing behind to pull."""
    _record_event(
        Observation(
            operation="base_update",
            outcome="not_behind",
            pull_mode=_pull_mode_label(pull_mode),
            base_kind=base_kind,
        )
    )


def _maybe_update_base_branch(
    context: _DonkeyContext,
    *,
    base_branch: str,
    pull_mode: _PullMode | None,
    base_kind: observability.BaseKind,
) -> None:
    """Update an opted-in, behind local base only after confirmation.

    A base with no local update target — a canonical tag, another remote's
    ref, or another non-branch ``refs/`` value — is accepted once Git
    resolves it and skips both the update and the prompt.
    """
    if pull_mode is None:
        _record_base_update("not_requested", "none", base_kind)
        return

    remote = _pull_remote(context)
    label = _pull_mode_label(pull_mode)
    local_branch = _local_branch_for_base(
        base_branch,
        remote=remote,
        remote_names=helpers._configured_remote_names(context.repo_home),
    )
    if local_branch is None:
        _record_base_update_skip(pull_mode=pull_mode, base_kind=base_kind)
        return

    behind = _base_branch_behind_count(
        context,
        base_branch=base_branch,
        local_branch=local_branch,
        prefix=_GIT_DONKEY_PREFIX,
    )
    if behind <= 0:
        _record_base_update_skip(pull_mode=pull_mode, base_kind=base_kind)
        return

    if not helpers._prompt_yes_no(
        f"Base branch '{local_branch}' is behind "
        f"'{context.remote}/{local_branch}' by {behind} commit(s). Pull "
        f"{pull_mode} it first?"
    ):
        _record_base_update("declined", label, base_kind)
        return

    _update_base_branch_in_worktree(
        context,
        base_branch=local_branch,
        pull_mode=pull_mode,
        base_kind=base_kind,
    )
