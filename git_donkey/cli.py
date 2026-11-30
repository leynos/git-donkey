"""Command-line interfaces for the git-donkey tools.

Provides CLI entrypoints for the git-donkey workflow tools. This module is the
console-script boundary: it owns Cyclopts argument parsing and delegates all
workflow behaviour to modules such as ``donkey``, ``track``, ``fafo``,
``incoming_outgoing``, ``plonk``, and ``template_cmd``.

This module exposes console scripts (git-donkey, git-track, git-fafo,
git-plonk, git-donkey-template, git-incoming, git-in, git-outgoing, and
git-out) registered in pyproject.toml. Each entrypoint maps to a workflow
runner.

Run with::

    git-donkey --help
    git-track --help
    git-fafo --help
    git-plonk --help
    git-donkey-template --help
    git-incoming --help
    git-outgoing --help
"""

from __future__ import annotations

import typing as typ

from cyclopts import App, Parameter

from git_donkey import donkey, fafo, incoming_outgoing, plonk, template_cmd, track

_donkey_app = App(
    name="git donkey",
    help=(
        "Create a linked worktree at ../{repo}.worktrees/{branch}, or under "
        "donkey.worktreesRoot when that is configured, branching from "
        "the first remote's default branch or an explicit base. A base may be "
        "a local branch name, '.', a remote-qualified branch such as "
        "origin/main, a tag, or any revision Git resolves to a commit. Fetches "
        "the first remote without pulling by default. --pull-rebase or "
        "--pull-ff enables a confirmation prompt to update a behind local "
        "base; a tag or commit base has no branch to update and never "
        "prompts. Reuses existing branches."
    ),
)


@_donkey_app.default
def _donkey_cli(
    branch_name: str,
    origin_branch: str | None = None,
    *,
    no_pull: bool = False,
    options: typ.Annotated[
        donkey._PullOptions,
        Parameter(name="*"),
    ] = donkey._DEFAULT_PULL_OPTIONS,
) -> None:
    """CLI wrapper for git-donkey."""
    raise SystemExit(
        donkey.run_git_donkey(
            branch_name,
            origin_branch,
            no_pull=no_pull,
            options=options,
        )
    )


_track_app = App(
    name="git track",
    help=(
        "Fetch from the first remote, then switch to an existing local branch "
        "and update it, or create a new tracking branch from remote/branch."
    ),
)


@_track_app.default
def _track_cli(branch: str) -> None:
    """CLI wrapper for git-track."""
    raise SystemExit(track.run_git_track(branch))


_fafo_app = App(
    name="git fafo",
    help=(
        "Scaffold and publish a new GitHub repository, optionally from "
        "agent-template-<language> using copier and git. Uses GITHUB_TOKEN/GH_TOKEN "
        "when set; otherwise runs device flow with default client ID "
        f"{fafo._DEFAULT_GITHUB_CLIENT_ID} (override via "
        "GIT_DONKEY_GITHUB_CLIENT_ID) and stores the token at "
        "~/.config/git-donkey/github-token (override via "
        "GIT_DONKEY_CREDENTIALS_FILE)."
    ),
)


@_fafo_app.default
def _fafo_cli(
    repo_name: str,
    language: str | None = None,
    *,
    trust: bool = False,
    yes: typ.Annotated[
        bool,
        Parameter(alias=["--yes", "-y"]),
    ] = False,
) -> None:
    """CLI wrapper for git-fafo."""
    token = fafo._github_token()
    raise SystemExit(
        fafo.run_git_fafo(
            repo_name,
            language,
            token=token,
            options=fafo._FafoOptions(trust=trust, yes=yes),
        )
    )


def git_donkey() -> None:
    """Console entrypoint for git-donkey."""
    _donkey_app()


def git_track() -> None:
    """Console entrypoint for git-track."""
    _track_app()


class _ComparisonRunner(typ.Protocol):
    """Callable surface shared by the incoming and outgoing runners."""

    def __call__(self, ref: str | None = None, *, fetch: bool = True) -> int:
        """Run one comparison and return its exit code."""


def _run_incoming_outgoing_cli(
    runner: _ComparisonRunner,
    ref: str | None,
    *,
    no_fetch: bool,
) -> None:
    """Run an incoming or outgoing comparison CLI wrapper."""
    raise SystemExit(runner(ref, fetch=not no_fetch))


_incoming_app = App(
    name="git incoming",
    help=(
        "Show commits present in the upstream or explicit ref and absent from "
        "HEAD; only remote-backed refs are fetched by default."
    ),
)


@_incoming_app.default
def _incoming_cli(
    ref: str | None = None,
    *,
    no_fetch: bool = False,
) -> None:
    """CLI wrapper for git-incoming."""
    _run_incoming_outgoing_cli(
        incoming_outgoing.run_git_incoming,
        ref,
        no_fetch=no_fetch,
    )


def git_incoming() -> None:
    """Console entrypoint for ``git-incoming``.

    Registered in ``pyproject.toml`` as the ``git-incoming`` console script.
    Parses arguments with Cyclopts through the shared ``git incoming`` app and
    delegates to ``incoming_outgoing.run_git_incoming``.

    Examples
    --------
    ::

        $ git-incoming origin/main
        abc1234 Fix parser edge case

    """
    _incoming_app()


def git_in() -> None:
    """Console entrypoint for ``git-in``, an alias of ``git-incoming``.

    Registered in ``pyproject.toml`` as the ``git-in`` console script. Shares
    the ``git incoming`` Cyclopts app with ``git_incoming`` and therefore
    behaves identically.

    Examples
    --------
    ::

        $ git-in --no-fetch

    """
    _incoming_app()


_outgoing_app = App(
    name="git outgoing",
    help=(
        "Show commits present in HEAD and absent from the upstream or explicit "
        "ref; only remote-backed refs are fetched by default."
    ),
)


@_outgoing_app.default
def _outgoing_cli(
    ref: str | None = None,
    *,
    no_fetch: bool = False,
) -> None:
    """CLI wrapper for git-outgoing."""
    _run_incoming_outgoing_cli(
        incoming_outgoing.run_git_outgoing,
        ref,
        no_fetch=no_fetch,
    )


def git_outgoing() -> None:
    """Console entrypoint for ``git-outgoing``.

    Registered in ``pyproject.toml`` as the ``git-outgoing`` console script.
    Parses arguments with Cyclopts through the shared ``git outgoing`` app and
    delegates to ``incoming_outgoing.run_git_outgoing``.

    Examples
    --------
    ::

        $ git-outgoing origin/main
        abc1234 Local commit

    """
    _outgoing_app()


def git_out() -> None:
    """Console entrypoint for ``git-out``, an alias of ``git-outgoing``.

    Registered in ``pyproject.toml`` as the ``git-out`` console script. Shares
    the ``git outgoing`` Cyclopts app with ``git_outgoing`` and therefore
    behaves identically.

    Examples
    --------
    ::

        $ git-out --no-fetch

    """
    _outgoing_app()


def git_fafo() -> None:
    """Console entrypoint for git-fafo."""
    _fafo_app()


_plonk_app = App(
    name="git plonk",
    help=(
        "Clean up git-donkey worktrees. Default mode removes completed "
        "worktrees, --soft removes generated directories, and --hard also "
        "deletes completed local branches. Completion is judged against the "
        "default branch the principal remote advertises, fetched before the "
        "sweep: offline branch markers and issue-history signals first, then a "
        "read-only GitHub merged-pull-request lookup when the remote is GitHub "
        "and gh is installed, then an opt-in gone-upstream check (a remote "
        "that hides refs cannot prove an upstream is gone). A candidate "
        "no tier resolves is reported as unverified and left in place. A "
        "completed worktree with uncommitted or untracked files is skipped and "
        "reported rather than forced, and its branch is kept. --dry-run "
        "previews planned actions without removing generated paths, worktrees, "
        "or branches."
    ),
)


@_plonk_app.default
def _plonk_cli(
    *,
    soft: bool = False,
    hard: bool = False,
    dry_run: bool = False,
    options: typ.Annotated[
        plonk._PlonkRunOptions,
        Parameter(name="*"),
    ] = plonk._DEFAULT_RUN_OPTIONS,
) -> None:
    """CLI wrapper for git-plonk."""
    raise SystemExit(
        plonk.run_git_plonk(
            soft=soft,
            hard=hard,
            dry_run=dry_run,
            options=options,
        )
    )


def git_plonk() -> None:
    """Console entrypoint for git-plonk."""
    _plonk_app()


_template_app = App(
    name="git donkey-template",
    help=(
        "Display and create the template directory for the current repository. "
        "Template files placed in this directory are automatically copied to new "
        "worktrees created by git-donkey."
    ),
)


@_template_app.default
def _template_cli() -> None:
    """CLI wrapper for git-donkey-template."""
    raise SystemExit(template_cmd.run_git_donkey_template())


def git_donkey_template() -> None:
    """Console entrypoint for git-donkey-template."""
    _template_app()
