"""Implement the git-plonk worktree cleanup command.

The command cleans worktrees created by ``git donkey``. Default and hard modes
resolve completion in tiers: offline branch-name markers and issue-history
signals first, then a read-only GitHub merged-pull-request lookup for the
principal remote, then the opt-in check that a branch's upstream is gone. Soft
mode only removes generated directories from linked worktrees and leaves Git
state untouched.

A completed worktree is only discarded when Git would discard it unprompted:
worktrees with modified, staged, or untracked files are skipped and reported, so
one dirty candidate cannot abandon the rest of the batch. Nothing here forces a
removal, and hard mode deletes a local branch only after its worktree is gone. A
branch Git refuses to delete is likewise reported, and the sweep continues. A
candidate no tier can resolve is reported as unverified and left in place.

Completion history is read from the principal remote's advertised default
branch, resolved through :mod:`git_donkey.remote_default`, which is the same
trunk `git donkey` creates worktrees from.

The implementation is split by responsibility:
:mod:`git_donkey.plonk_adapters` owns the Git and filesystem boundaries,
:mod:`git_donkey.plonk_completion` owns the completion tiers,
:mod:`git_donkey.plonk_cleanup` performs the planned removals,
:mod:`git_donkey.plonk_record_housekeeping` owns the repository-wide record
sweep and tombstone prune, and :mod:`git_donkey.plonk_workflow` owns options,
logs, and bounded observations.
This module resolves the repository state and orchestrates one run.
"""

from __future__ import annotations

import logging
import os
import typing as typ
from pathlib import Path

from git import GitCommandError, Repo

from git_donkey import helpers, layout, plonk_github, remote_default, stack_writes
from git_donkey.plonk_adapters import (
    _FilesystemCleanupAdapter,
    _GitWorktreeAdapter,
)
from git_donkey.plonk_cleanup import (
    _clean_removable,
    _CleanupSurfaces,
    _CleanupTally,
    _default_surfaces,
)
from git_donkey.plonk_completion import (
    _offline_evidence,
    _resolve_fallbacks,
    _SweepState,
)
from git_donkey.plonk_record_housekeeping import _RecordSweep, _sweep_records
from git_donkey.plonk_records import (
    GIT_PLONK_PREFIX,
    MergedPullRequestLookup,
    _GitPort,
    _PlonkCandidate,
    _PlonkContext,
    _PlonkMode,
    _PlonkResult,
    _RemovableCandidate,
    _SoftPlonkContext,
    _UnverifiedWorktree,
)
from git_donkey.plonk_selection import (
    _donkey_worktree_candidates,
    _donkey_worktree_paths,
)
from git_donkey.plonk_summary import _render_summary
from git_donkey.plonk_workflow import (
    _DEFAULT_CLEANUP_OPTIONS,
    _DEFAULT_RUN_OPTIONS,
    _GITHUB_FALLBACK_NOTICE,
    _CleanupOptions,
    _log_plonk_candidates_selected,
    _log_plonk_cleanup_start,
    _PlonkRunOptions,
)

_LOGGER = logging.getLogger(__name__)

__all__ = ["_GitWorktreeAdapter", "_UnverifiedWorktree"]
"""Names re-exported for the suites that reach them through this module.

The adapter lives in :mod:`git_donkey.plonk_adapters`, and
``_UnverifiedWorktree`` in :mod:`git_donkey.plonk_records`; the suites drive
both as attributes of this module, which is where they were before the splits
that moved them. Naming them here keeps each re-export a deliberate interface
rather than an unused import.
"""


def _advertised_trunk(repo: Repo) -> tuple[str, str]:
    """Return the principal remote and the default branch it advertises.

    The local ``refs/remotes/<remote>/HEAD`` alias is never consulted: a fetch
    can leave it naming a branch the remote no longer advertises. Neither is
    local ``main``, which is not trunk in repositories that default elsewhere.
    Reading the advertisement is the query half of trunk resolution; the fetch
    belongs to :func:`_resolve_trunk`.

    Parameters
    ----------
    repo : Repo
        Repository whose principal remote is queried.

    Returns
    -------
    tuple[str, str]
        The remote name and the branch its ``HEAD`` advertises.

    Raises
    ------
    SystemExit
        If no remote is configured or it advertises no default branch.

    """
    remote = remote_default.principal_remote(repo, GIT_PLONK_PREFIX)
    branch = remote_default.discover_default_branch(repo, remote, GIT_PLONK_PREFIX)
    return remote, branch


def _resolve_trunk(repo: Repo) -> tuple[str, str, str]:
    """Return the principal remote, its advertised branch, and the fetched ref.

    Parameters
    ----------
    repo : Repo
        Repository whose principal remote is queried and fetched from.

    Returns
    -------
    tuple[str, str, str]
        The remote name, the branch its ``HEAD`` advertises, and that branch's
        fetched remote-tracking ref.

    """
    remote, branch = _advertised_trunk(repo)
    trunk_ref = remote_default.fetch_default_branch_ref(
        repo,
        remote,
        branch,
        GIT_PLONK_PREFIX,
    )
    return remote, branch, trunk_ref


def _configured_remote_url(repo: Repo, remote: str) -> str:
    """Return the raw configured URL for ``remote``, without ``insteadOf`` rewrite.

    The GitHub fallback must see the URL the user configured, not the endpoint
    a URL rewrite sends traffic to: a repository whose remote is rewritten to a
    local mirror is still a GitHub repository. A remote may configure several
    URLs; Git fetches from the first, so that is the one parsed here. An
    unreadable or unset value disables the fallback rather than guessing a
    repository.

    Returns
    -------
    str
        The first raw configured URL, or an empty string when it cannot be
        read.

    """
    try:
        values = repo.git.config("--get-all", f"remote.{remote}.url").splitlines()
    except GitCommandError:
        return ""
    return values[0] if values else ""


def _resolve_layout(
    repo: Repo,
    stanzas: list[dict[str, object]],
) -> layout.RepositoryLayout:
    """Resolve the repository layout, exiting with a usage error on failure."""
    try:
        return layout.resolve_layout(repo, stanzas)
    except layout.LayoutError as exc:
        helpers._die(GIT_PLONK_PREFIX, str(exc), 2)


def _load_plonk_context() -> _PlonkContext:
    """Load the anchor repository, worktree stanzas, root, and trunk ref."""
    repo_cwd = helpers._find_repo(GIT_PLONK_PREFIX)
    invoking_worktree = (
        Path(repo_cwd.working_tree_dir).resolve()
        if repo_cwd.working_tree_dir is not None
        else None
    )
    stanzas = helpers._parse_worktree_porcelain(repo_cwd)
    resolved = _resolve_layout(repo_cwd, stanzas)
    os.chdir(resolved.anchor_dir)
    repo_home = Repo(resolved.anchor_dir)
    remote, branch, trunk_ref = _resolve_trunk(repo_home)
    return _PlonkContext(
        repo_home=repo_home,
        stanzas=stanzas,
        worktrees_root=resolved.worktrees_root,
        anchor_dir=resolved.anchor_dir,
        trunk_ref=trunk_ref,
        invoking_worktree=invoking_worktree,
        remote=remote,
        branch=branch,
        github_repository=plonk_github.parse_github_remote_url(
            _configured_remote_url(repo_home, remote)
        ),
    )


def _load_soft_plonk_context() -> _SoftPlonkContext:
    """Load only worktree state required by soft cleanup."""
    repo_cwd = helpers._find_repo(GIT_PLONK_PREFIX)
    stanzas = helpers._parse_worktree_porcelain(repo_cwd)
    resolved = _resolve_layout(repo_cwd, stanzas)
    return _SoftPlonkContext(
        stanzas=stanzas,
        worktrees_root=resolved.worktrees_root,
        anchor_dir=resolved.anchor_dir,
    )


def _run_soft(
    context: _SoftPlonkContext,
    filesystem: _FilesystemCleanupAdapter | None = None,
    *,
    dry_run: bool = False,
) -> _PlonkResult:
    """Run soft cleanup for every git-donkey worktree."""
    worktree_paths = _donkey_worktree_paths(
        context.stanzas, context.worktrees_root, context.anchor_dir
    )
    _LOGGER.info(
        "Starting git-plonk soft cleanup",
        extra={
            "mode": _PlonkMode.SOFT.value,
            "worktrees_root": context.worktrees_root.as_posix(),
            "inspected_worktrees": len(worktree_paths),
        },
    )
    cleanup = filesystem or _FilesystemCleanupAdapter()
    cleaned_paths: list[Path] = []
    for worktree_path in worktree_paths:
        removed_paths = (
            cleanup.soft_targets(worktree_path)
            if dry_run
            else cleanup.remove_soft_targets(worktree_path)
        )
        cleaned_paths.extend(removed_paths)
        _LOGGER.info(
            "Planned generated path cleanup"
            if dry_run
            else "Cleaned generated paths from git-plonk worktree",
            extra={
                "mode": _PlonkMode.SOFT.value,
                "operation": "soft_cleanup",
                "dry_run": dry_run,
                "worktree": worktree_path.as_posix(),
                "removed_count": len(removed_paths),
            },
        )
    return _PlonkResult(
        mode=_PlonkMode.SOFT,
        is_dry_run=dry_run,
        inspected_worktrees=len(worktree_paths),
        cleaned_paths=tuple(cleaned_paths),
    )


def _prepare_candidates(
    state: _SweepState,
    candidates: typ.Sequence[_PlonkCandidate],
    invoking_worktree: Path | None,
) -> tuple[list[_PlonkCandidate], list[_PlonkCandidate], list[_PlonkCandidate]]:
    """Partition candidates around the evidence the sweep has already resolved.

    The offline evidence was recorded by the caller, so this unit only reads
    it to decide which candidates the fallback tiers may still consider.

    Returns
    -------
    tuple[list[_PlonkCandidate], list[_PlonkCandidate], list[_PlonkCandidate]]
        The offline-completed candidates, those of them outside the invoking
        worktree, and every candidate the fallback tiers may consider.

    """
    offline_completed = [
        candidate
        for candidate in candidates
        if candidate.branch_name in state.resolutions
    ]
    removable_offline = [
        candidate
        for candidate in offline_completed
        if candidate.worktree_path != invoking_worktree
    ]
    active = [
        candidate
        for candidate in candidates
        if candidate.worktree_path != invoking_worktree
    ]
    return offline_completed, removable_offline, active


def _resolve_github_lookup(
    context: _PlonkContext,
    options: _CleanupOptions,
) -> MergedPullRequestLookup | None:
    """Resolve the merged-pull-request lookup once, before the sweep starts.

    The tier is available only for a GitHub principal remote when the caller
    has not disabled it. An explicitly injected lookup always wins, so tests
    and embedders never reach for ``gh``. A missing ``gh`` is reported once
    here, as a notice, and leaves the tier unavailable so the sweep fails
    closed.

    Returns
    -------
    MergedPullRequestLookup | None
        The lookup to use, or ``None`` when the tier is disabled or unavailable.

    """
    if options.no_github or context.github_repository is None:
        return None
    if options.github_lookup is not None:
        return options.github_lookup
    if not plonk_github.gh_available():
        helpers._eprint(f"{GIT_PLONK_PREFIX}: {_GITHUB_FALLBACK_NOTICE}")
        return None
    return plonk_github.merged_pull_request


def _removable_pairs(
    state: _SweepState,
    active_candidates: typ.Sequence[_PlonkCandidate],
) -> list[_RemovableCandidate]:
    """Pair each active candidate with the evidence that completed it.

    Returns
    -------
    list[_RemovableCandidate]
        The candidates some tier resolved, each with its evidence; a candidate
        no tier resolved is left out and is reported as unverified instead.

    """
    return [
        _RemovableCandidate(candidate, state.resolutions[candidate.branch_name])
        for candidate in active_candidates
        if candidate.branch_name in state.resolutions
    ]


def _surfaces(
    context: _PlonkContext,
    adapters: _GitPort | _CleanupSurfaces | None,
) -> _CleanupSurfaces:
    """Return the Git and record surfaces a sweep runs through.

    A caller may pass a bare Git adapter, a pair of surfaces, or nothing. A
    bare adapter is paired with the repository's own record store, so a sweep
    driven by a test double can still supply the record double it asserts
    against while the default path builds both from the repository.

    Parameters
    ----------
    context : _PlonkContext
        Resolved repository state the sweep runs against.
    adapters : _GitPort | _CleanupSurfaces | None
        The Git adapter alone, both surfaces, or nothing for the repository's
        own.

    Returns
    -------
    _CleanupSurfaces
        The adapter and the record store the sweep writes through.

    """
    match adapters:
        case _CleanupSurfaces():
            return adapters
        case None:
            return _default_surfaces(context)
        case adapter:
            return _CleanupSurfaces(
                adapter=adapter,
                records=stack_writes.GitStackRecordWriter(context.repo_home),
            )


def _result_from(
    mode: _PlonkMode,
    tally: _CleanupTally,
    sweep: _RecordSweep,
    *,
    dry_run: bool,
) -> _PlonkResult:
    """Assemble the result a completed run reports from its collected halves.

    The two halves are the cleanup tally — what the sweep removed, skipped, or
    could not finish — and the record sweep, whose sections report apart from
    the removals because a tombstone preserves what a deletion would lose
    rather than removing anything.

    Parameters
    ----------
    mode : _PlonkMode
        Mode the sweep ran in, which the result carries.
    tally : _CleanupTally
        What the candidates contributed, including the unverified ones.
    sweep : _RecordSweep
        What the record lifecycle preserved, cleared, and pruned.
    dry_run : bool, keyword-only
        Whether the run planned the work without performing it.

    Returns
    -------
    _PlonkResult
        What the run removed, skipped, left unverified, failed to delete, and
        preserved or cleared.

    """
    return _PlonkResult(
        mode=mode,
        is_dry_run=dry_run,
        inspected_worktrees=tally.inspected,
        removed_worktrees=tuple(tally.removed_worktrees),
        removal_evidence=tuple(tally.removal_evidence),
        removed_branches=tuple(tally.removed_branches),
        skipped_worktrees=tuple(tally.skipped_worktrees),
        unverified_worktrees=tuple(tally.unverified_worktrees),
        failed_branch_deletions=tuple(tally.failed_branch_deletions),
        entombed_branches=tuple(tally.entombed_branches),
        failed_entombments=tuple(tally.failed_entombments),
        uncleared_records=tuple(tally.uncleared_records),
        swept_records=sweep.swept,
        unrescuable_records=sweep.unrescuable,
        pruned_tombstones=sweep.pruned,
        tombstone_expire=sweep.expire,
    )


def _run_completed_cleanup(
    context: _PlonkContext,
    mode: _PlonkMode,
    adapters: _GitPort | _CleanupSurfaces | None = None,
    *,
    options: _CleanupOptions = _DEFAULT_CLEANUP_OPTIONS,
) -> _PlonkResult:
    """Remove completed worktrees and optionally their local branches.

    The record lifecycle is repository-wide and runs first, so a retention
    window that cannot be read stops the run while the candidates are still
    whole. Completion is then resolved in tiers: offline history evidence
    first, then the GitHub merged-pull-request fallback, then the opt-in
    upstream check. The invoking worktree is excluded after history resolution
    and before either fallback, so no lookup is spent on a worktree the sweep
    may not touch. Candidates no tier resolves are reported as unverified and
    survive.

    Returns
    -------
    _PlonkResult
        What the sweep removed, skipped, left unverified, or failed to delete,
        plus what the record lifecycle preserved or cleared.

    """
    surfaces = _surfaces(context, adapters)
    adapter = surfaces.adapter
    state = _SweepState(
        context=context,
        adapter=adapter,
        mode=mode,
        options=options,
        records=surfaces.records,
        github_lookup=_resolve_github_lookup(context, options),
    )
    _log_plonk_cleanup_start(mode, context)
    sweep = _sweep_records(surfaces.records, mode, dry_run=options.dry_run)
    candidate_list: list[_PlonkCandidate] = _donkey_worktree_candidates(
        context.stanzas, context.worktrees_root, context.anchor_dir
    )
    state.resolutions.update(
        _offline_evidence(candidate_list, adapter, context.trunk_ref)
    )
    offline_completed, removable_offline, active_candidates = _prepare_candidates(
        state,
        candidate_list,
        context.invoking_worktree,
    )
    _log_plonk_candidates_selected(
        mode,
        candidate_list,
        offline_completed,
        removable_offline,
    )
    unverified = _resolve_fallbacks(state, active_candidates)
    tally = _clean_removable(state, _removable_pairs(state, active_candidates))
    tally.unverified_worktrees.extend(unverified)
    tally.inspected = len(candidate_list)

    return _result_from(mode, tally, sweep, dry_run=options.dry_run)


def _validate_plonk_options(
    *,
    soft: bool,
    hard: bool,
    options: _PlonkRunOptions,
) -> None:
    """Exit when the requested cleanup modes cannot run together."""
    if soft and hard:
        helpers._die(
            GIT_PLONK_PREFIX,
            "--soft and --hard are mutually exclusive",
            2,
        )
    if soft and options.no_github:
        helpers._die(
            GIT_PLONK_PREFIX,
            "--soft and --no-github are mutually exclusive",
            2,
        )
    if soft and options.upstream_gone:
        helpers._die(
            GIT_PLONK_PREFIX,
            "--soft and --upstream-gone are mutually exclusive",
            2,
        )


def run_git_plonk(
    *,
    soft: bool = False,
    hard: bool = False,
    dry_run: bool = False,
    options: _PlonkRunOptions = _DEFAULT_RUN_OPTIONS,
) -> int:
    """Run the git-plonk cleanup workflow.

    Parameters
    ----------
    soft : bool, optional
        Remove generated directories from git-donkey worktrees without removing
        worktrees or branches.
    hard : bool, optional
        Remove completed git-donkey worktrees and delete their local branches.
    dry_run : bool, optional
        Print planned cleanup actions without removing paths or branches.
    options : _PlonkRunOptions, optional
        Completion tiers to enable or disable. Neither option is valid with
        ``soft``, which does not judge completion at all.

    Returns
    -------
    int
        The desired process exit code: 0 when the sweep did everything it
        planned, otherwise 1.

    Notes
    -----
    Completed worktrees holding uncommitted, staged, or untracked files are
    skipped and reported instead of being force-removed, and their local
    branches are kept even in hard mode. Ignored files, such as build output
    under a gitignored directory, do not block cleanup. A skip, like an
    unverified worktree, is a decision about that worktree rather than a
    failure of the run, so neither changes the exit code; a branch Git refused
    to delete does, because the repository is left in a state the caller asked
    to change. A branch whose tip could not be preserved as a tombstone is left
    in place and reported the same way, so a hard run never deletes a branch it
    cannot first record.

    """
    _validate_plonk_options(soft=soft, hard=hard, options=options)

    if soft:
        soft_context = _load_soft_plonk_context()
        result = _run_soft(soft_context, dry_run=dry_run)
    else:
        context = _load_plonk_context()
        mode = _PlonkMode.HARD if hard else _PlonkMode.DEFAULT
        result = _run_completed_cleanup(
            context,
            mode,
            options=_CleanupOptions(
                dry_run=dry_run,
                no_github=options.no_github,
                upstream_gone=options.upstream_gone,
            ),
        )

    print(_render_summary(result))
    return 1 if result.is_incomplete() else 0
