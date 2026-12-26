==========
git-donkey
==========
Create linked Git worktrees
---------------------------

:Manual section: 1
:Manual group: Git-donkey manual

SYNOPSIS
========

**git donkey** *BRANCH_NAME* [*ORIGIN_BRANCH*]
[**--pull-rebase** | **--pull-ff** | **--no-pull**]

**git-donkey** *BRANCH_NAME* [*ORIGIN_BRANCH*]
[**--pull-rebase** | **--pull-ff** | **--no-pull**]

DESCRIPTION
===========

Create a linked worktree at ``../{repo}.worktrees/{branch}``, a sibling of the
main worktree.
In a bare repository, whose checkouts are all linked worktrees, the worktree is
created at ``~/.local/state/git-donkey/worktrees/{repo_remote_name}.worktrees/{branch}``.
The name is the final component of the first remote URL with ``.git`` removed.
When no remote URL is available, the parent directory name of the bare
``.git`` directory is used, or ``.git`` if that name is unavailable. Name
collisions are accepted for now.
The ``donkey.worktreesRoot`` Git configuration value replaces either
directory; a relative value is resolved against the main worktree or the bare
repository.
Run the command from a checkout on a branch. A detached caller exits with
status 2, including when invoked directly in the bare directory.
With a remote, the base defaults to the first configured remote's advertised
default branch. Alternatively, supply an explicit base: a branch name, ``.`` for the branch checked out in
the calling working directory including when called from a linked worktree, a
remote-qualified branch such as ``origin/main``, a tag, or any revision Git
resolves to a commit.
The default branch need not be named ``main``, and the remote need not be
named ``origin``.
When a remote is configured, the command fetches the first configured remote
before resolving an explicit base; a ref belonging to another configured
remote is resolved as that fetch left it. A bare repository without remotes
uses its local ``HEAD`` as the default base, or the supplied explicit base,
without fetching. Without a remote, ``--pull-rebase`` and ``--pull-ff``
exit with status 2 before creating a worktree. ``--no-pull`` still succeeds.
Reuse an existing local or remote branch rather than create it again.

An explicit base is interpreted in this order: a fully qualified ``refs/``
value is used as written, and a missing canonical ref — including the ref
component of an expression such as ``refs/remotes/origin/main~1`` — is an
error rather than a search of other namespaces; otherwise a literal local
branch name keeps its own meaning; otherwise a configured
``<remote>/<branch>`` whose remote-tracking ref exists is used; otherwise Git
resolves the value to a commit.
Revision expressions resolve in the calling checkout, including when it is a
linked worktree.

By default the command does not pull, rebase, or prompt. When a remote is
configured, it fetches remote references. The implicit remote base excludes
unpublished local commits and uncommitted changes. If the first configured
remote advertises no default branch, supply an explicit base.
Without a remote, an attached linked worktree can use the commit of a
detached bare ``HEAD`` as its default base.

An existing worktree path or a branch checked out elsewhere is a conflict.

After creating the worktree, copy the repository's template overlay into it.
Existing destination files receive a warning and are overwritten.
See **git-donkey-template**\ (1) for template directory discovery.

OPTIONS
=======

BRANCH_NAME
    Branch to check out in the new worktree.

ORIGIN_BRANCH
    Base for the new branch. Defaults to the first configured remote's
    default branch or, in a bare repository without remotes, its local
    ``HEAD``.
    Accepts a local branch name, ``.`` for the calling branch, a
    remote-qualified branch such as ``origin/main``, a tag, or any revision
    Git resolves to a commit. A local branch name takes precedence over the
    remote-tracking ref it might also spell.

--pull-rebase
    Prompt to run ``git pull --rebase`` when the local base is behind its
    remote counterpart.

--pull-ff
    Prompt to update the local base with ``git pull --no-rebase --ff-only``
    when it is behind. Divergent histories fail rather than being merged or
    rebased, regardless of configured pull preferences.

--no-pull
    Do not update the local base. This is the default and remains supported
    for compatibility. The command still fetches when a remote is configured.

These three options are mutually exclusive. A declined prompt, or a
non-interactive terminal, skips the update. An approved update runs only in
the worktree holding the selected local base; when that branch is not checked
out, the command fails rather than updating an unrelated primary checkout.
With a remote and an omitted base, the new branch starts at the fetched remote
commit even when an approved update moves the local default branch. Supply
the local base explicitly, or use ``.``, to include local commits.
A base qualified by the principal remote, such as ``origin/main``, updates
the local branch of the same name, as an omitted base does, while the new
branch still starts at the remote-tracking commit. A base qualified by
another configured remote names no local branch this command updates. A base
that names a tag or commit also has no branch to update, so neither prompts
nor updates.

-h, --help
    Display command-line help and exit.

--version
    Display the installed version and exit.

FILES
=====

On Linux, template overlays live under
``${XDG_DATA_HOME:-$HOME/.local/share}/git-donkey/template/<repo-url-slug>``.
Other platforms use their platform-specific user data directory.

EXAMPLES
========

Create a worktree from the remote's default branch::

    git donkey feature/example

Use the current branch as the base::

    git donkey feature/example .

Start from the fetched remote tip even when local ``main`` is stale::

    git donkey feature/example origin/main

Start from a tag or a commit::

    git donkey feature/example v1.2.0
    git donkey feature/example 4f3c2a1

Update a local base by rebase before creating the worktree::

    git donkey feature/example release/1.2 --pull-rebase

Allow only a fast-forward update of the base::

    git donkey feature/example release/1.2 --pull-ff

SEE ALSO
========

**git**\ (1), **git-worktree**\ (1), **git-track**\ (1),
**git-plonk**\ (1), **git-donkey-template**\ (1)
