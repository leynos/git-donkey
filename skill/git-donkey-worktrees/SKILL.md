---
name: git-donkey-worktrees
description: >-
  Manage linked Git worktrees with git donkey and git plonk. Use when creating
  an isolated branch checkout, locating or reusing an existing worktree,
  preparing a stacked branch, retiring completed worktrees, or explicitly
  cleaning generated directories across donkey worktrees. Do not activate for
  ordinary editing, committing, or pull-request review in an already selected
  checkout. Includes remote-default bases, opt-in pulls, template overlays,
  and dry-run-first cleanup with checks that protect other agents' work.
compatibility: >-
  Requires Git and both git-donkey and git-plonk on PATH. Verify that git
  donkey --help supports remote-default bases, --no-pull, --pull-ff, and
  --pull-rebase, and that git plonk --help supports --soft, --hard, --dry-run,
  --no-github, and --upstream-gone, describes the offline, GitHub, and upstream
  completion tiers, and describes skipping worktrees with uncommitted or
  untracked files, since older releases force removal instead.
---

# Worktree management with git donkey and git plonk

Use `git donkey` to create isolated checkouts and `git plonk` to retire them.
Preserve existing checkouts, unpublished commits, and other agents' work. Treat
creation, history rewriting, and deletion as separate operations with separate
authorization; creating a worktree does not authorize later cleanup.

## Establish the task and repository

1. Read the repository's `AGENTS.md` and applicable local instructions.
   Establish the requested branch, operation, and owner. Reuse an existing
   assigned worktree rather than create another checkout merely because a task
   resumed.
2. Check the installed interface before relying on these workflows:

   ```bash
   git donkey --help
   git plonk --help
   ```

   Older installations may use different defaults or lack dry-run support. Stop
   and report a mismatch; do not improvise flags or silently install an
   upgrade. The package also supplies `git-donkey(1)` and `git-plonk(1)` manual
   pages.
3. Inspect the calling checkout and the shared worktree inventory:

   ```bash
   git rev-parse --show-toplevel
   git symbolic-ref --quiet --short HEAD
   git status --short --branch --untracked-files=all
   git worktree list --porcelain
   git remote -v
   ```

   A detached `HEAD` requires an explicit decision about the calling checkout;
   the current donkey workflow expects a checked-out branch even when the base
   argument is omitted. Do not switch a shared checkout to make it proceed.
4. Identify the anchor and configured remotes. The anchor is the main
   worktree, or the bare repository when the first inventory entry is marked
   `bare`. When configured, donkey and plonk select the first remote, not
   necessarily `origin`. Donkey uses its advertised default branch. A bare
   repository with no remotes uses local `HEAD` or an explicit base without
   fetching or pulling. Plonk still requires a remote. Do not change remote
   configuration to make an assumption fit. Donkey reports `Using remote: ...`
   when it has selected one; verify that this agrees with the intended remote.
5. Coordinate with other agents before changing shared branch or worktree state.
   Worktrees have separate working files but share repository refs and other
   Git metadata. A new checkout is not a separate clone or a permission
   boundary.

In the examples below, assign shell variables to inspected values before use.
`main_worktree` and `worktree` mean absolute checkout paths, not branch names.
Use porcelain output as structured data; do not split worktree paths on spaces.
For programmatic parsing, prefer `git worktree list --porcelain -z` and a
NUL-aware parser rather than a shell loop.

## Create an independent worktree

Follow existing issue or roadmap naming conventions when the task has a real
identifier. Do not invent an issue number to enable cleanup. Ordinary feature
names are valid, but completion for them may depend on the GitHub fallback,
which requires a GitHub principal remote, an installed and authenticated `gh`,
and a merged pull request whose head branch, base branch, head owner, and head
commit match.

Validate a task-specific branch name, then let donkey select the remote default:

```bash
branch='feature/worktree-task'
git check-ref-format --branch "$branch"
git donkey "$branch"
```

Run the steps individually and stop on failure. For a **new** branch, the
omitted base means the default branch currently advertised by the principal
remote, fetched into a remote-tracking ref. It does not mean the primary
checkout's branch, local `main`, a stale remote `HEAD` alias, or the invoking
feature branch. A missing remote default is an error, not permission to
substitute local `main`.

With a configured remote, the normal workflow fetches but does not pull,
rebase, or prompt to update a base checkout. `--no-pull` explicitly selects
that same behaviour; it is not an offline mode, and an explicit local base
still does not bypass the initial fetch. The no-remote bare-repository path is
the exception and uses local refs without fetching.

New branches do not automatically track the remote default branch. Publishing
and setting a feature branch's upstream are separate, authorized actions; do
not point its upstream at trunk merely to silence a missing-upstream error.

### Choose a different base deliberately

Use a named base branch to include its committed local state without pulling:

```bash
git donkey feature/release-fix release/1.2
```

To root a new branch on the fetched remote tip, name the canonical
remote-tracking ref. This is the form to use when local `main` is stale and no
pull was requested, and it still selects the remote tip when a local branch
literally spells `origin/main`:

```bash
git donkey feature/remote-tip refs/remotes/origin/main
```

To stack new work on the invoking worktree's branch, run these commands **from
the intended parent worktree**. Record its branch and tip commit before
creation:

```bash
git branch --show-current
git rev-parse HEAD
git donkey feature/child .
```

`.` selects the branch checked out in the calling directory, including a linked
worktree. It includes that branch's commits, not its uncommitted or untracked
files. Keep the recorded parent tip with the task's handover notes.

A supplied base affects **new branches only**. It does not reset or rebase an
existing feature branch. The base accepts a local branch name, `.`, a
remote-qualified branch such as `origin/main`, a tag, or any revision Git
resolves to a commit. A canonical `refs/...` value is used as written, and a
missing one — including the ref component of an expression such as
`refs/remotes/origin/main~1` — is rejected rather than searched for in another
namespace. For other inputs, Git commit resolution applies only after a literal
local branch of that name and a configured remote-tracking ref have been ruled
out. Only the principal remote is fetched; another configured remote's ref is
resolved as that fetch left it and never triggers a local-base update.

### Update a base only when requested

These are alternative, explicit operations, not part of normal creation:

```bash
git donkey feature/ff-task release/1.2 --pull-ff
```

```bash
git donkey feature/rebase-task release/1.2 --pull-rebase
```

`--pull-ff` offers a fast-forward-only pull; divergence fails without merging
or rebasing. `--pull-rebase` offers a pull with rebase. Both retain a
confirmation prompt when the local base is behind. A declined prompt or
non-interactive terminal skips the update; the flag alone does not prove an
update happened. Never pipe an automatic confirmation into this workflow.

The options `--pull-ff`, `--pull-rebase`, and `--no-pull` are mutually
exclusive. An approved update runs in the worktree holding the selected local
base. An unavailable base checkout is not permission to update another branch.
With an omitted base, creation still uses the remote commit even after an
approved local-base update; name the local base or use `.` to include its local
commits.

## Reuse, locate, and verify

Donkey prefers an existing local branch, then a same-named branch on the
principal remote, and otherwise creates a new branch. A remote-only branch gets
a local tracking branch. An existing local branch keeps its upstream, or needs
a same-named remote branch from which donkey can set one. A local-only branch
without an upstream can therefore fail; do not invent an upstream or push it
without authorization.

If Git already lists the requested branch in a worktree, inspect that path and
its owner. Reuse it only when assigned or explicitly handed over. Donkey treats
an occupied branch or an existing target path as a conflict, not an idempotent
success. Do not delete the path, reset the branch, prune metadata, or force a
second checkout to bypass the conflict.

The layout is a sibling of the **main worktree**:
`<main-parent>/<main-name>.worktrees/<branch>`. A bare repository has no main
worktree, so its default is
`~/.local/state/git-donkey/worktrees/{repo_remote_name}.worktrees/<branch>`.
The name is the last component of the first remote URL, with `.git` removed. If
that is unavailable, use the parent directory name of the bare `.git`
directory. Name collisions are accepted for now. A session manager's own
directory, such as `<container>/worktrees/`, is never used. An explicit
`git config donkey.worktreesRoot` value and the normal main-worktree default
keep their existing behaviour. Read the setting, but do not change it without
the user's instruction. Branch slashes create nested path components. The
default is not necessarily relative to the shell's current directory. After
creation, read the inventory again and select the path for the exact
`refs/heads/<branch>` entry:

```bash
git worktree list --porcelain
git -C "$worktree" branch --show-current
git -C "$worktree" rev-parse HEAD
git -C "$worktree" status --short --branch --untracked-files=all
git -C "$worktree" diff --no-ext-diff --stat
```

Confirm the expected branch and, for a new branch, the selected starting
commit. Recheck any pre-existing checkout whose preservation matters. Do not
assume a successful command changed the parent shell's directory; use `git -C`
or enter the verified path explicitly before editing. Read the new checkout's
applicable instructions before starting work.

### Account for template overlays and partial creation

Donkey automatically copies repository template overlays into new worktrees. An
overlay can overwrite tracked files after issuing a warning, so a newly created
worktree need not be clean. Inspect its status and diff before editing or
committing; never sweep unrelated template changes into the task's commit. Do
not dump local configuration or credentials into logs.

`git donkey-template` displays **and creates** the template directory. It is
not a read-only inspection command and is unnecessary for ordinary worktree
creation. Do not change templates as a side effect of managing a worktree.

An overlay failure can leave a successfully created worktree behind even when
donkey reports failure. Inspect the inventory and partial changes before any
retry. Do not run cleanup to erase evidence or blindly repeat creation.

## Maintain a stack without guessing history

After a parent branch merges, especially by squash merge, neither donkey nor
plonk determines the correct child-branch rebase boundary. Keep the recorded
parent tip and branch relationship. Hand history rewriting to the repository's
rebase workflow, with verified old and new boundaries and its own safety
checks. Do not derive the old boundary from a post-squash merge-base alone, and
do not retire a parent worktree until its dependent work has been accounted for.

## Clean up only after a reviewed preview

**Read [the cleanup checklist](references/cleanup.md) before every cleanup,
including `--soft`.** It documents safeguards the command does not enforce.
Plonk resolves completion from offline history, then the read-only GitHub
merged-pull-request fallback, then the opt-in gone-upstream check, and reports
each removal's signal. A candidate no tier resolves is reported as unverified
and kept. None of these signals proves that current work is safe to discard:
plonk skips a completed worktree holding modified, staged, or untracked files
and reports it, but it deletes ignored files with the worktree, and `--hard`
deletes a removed worktree's local branch only while it still points at the
commit the sweep recorded, without a merged check.

Default and hard runs, previews included, contact the principal remote: plonk
discovers and fetches its advertised default branch before every sweep, and
fails without removing anything when the remote is unreachable or advertises no
default branch. A GitHub fallback, when enabled, additionally queries `gh`; use
`--no-github` to suppress that GitHub API call, not the required trunk fetch.
Start with the preview for the requested mode and the exact flags from a
deliberately selected invoking worktree, normally the main worktree, or the
bare directory in a bare collection. Keep that location and those flags
unchanged between preview and execution:

```bash
git -C "$main_worktree" plonk --dry-run
```

Use `--soft --dry-run` for generated directories or `--hard --dry-run` only
when branch deletion is in scope. Add `--no-github` to suppress the GitHub API
lookup (the trunk fetch still happens), or `--upstream-gone` only when the
operator accepts that a deleted branch may have been abandoned rather than
merged; either flag changes the candidate set, so re-review the preview. There
is no documented per-path or per-branch selector. If the preview reaches beyond
the authorized scope, do not execute that plonk mode. A no-op result is not a
reason to escalate to `--hard` or `--soft`.

## Report the result

For creation or reuse, report the branch, absolute worktree path, chosen base,
starting commit, whether any pull occurred, and unexpected overlay changes. For
cleanup, report the mode and completion flags, inspected trunk ref, reviewed
targets, each default or hard worktree removal's completion signal, the
generated paths removed by soft cleanup, retained branches, each skipped
worktree with its reported reason, each unverified worktree with its fixed
reason, any failed branch deletion, and the exit status. Skips and unverified
worktrees exit `0`; a refused branch deletion exits `1` with its worktree
already removed. Distinguish a preview, a completed operation, and a partial
failure. Do not imply a push, merge, rebase, or remote-branch deletion took
place when none was requested or performed.
