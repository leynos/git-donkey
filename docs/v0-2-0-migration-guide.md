# git-donkey 0.2.0 migration guide

This guide covers the user-visible changes in the forthcoming git-donkey 0.2.0
release, for users upgrading from 0.1.0: the base-selection and base-update
changes to `git donkey`, the cleanup-safety changes to `git plonk`, and the new
`git incoming` and `git outgoing` comparison commands. The
[default-base and pull-mode design](default-base-and-pull-modes.md) records the
full contract for the base changes, and the
[plonk cleanup policy](plonk-cleanup-policy.md) records the cleanup contract;
this guide focuses on the user-visible differences and the commands that
replace the old defaults.

## Who is affected

The base-selection and base-update changes apply to `git donkey`, and the
cleanup changes apply to `git plonk`. `git track`, `git fafo`, and
`git donkey-template` are unchanged. The release also adds `git incoming` and
`git outgoing`; nothing existing is removed or renamed, so the 0.1.0 command
surface keeps working unchanged.

- Repositories whose default branch is not `main`, or whose principal remote
  is not `origin`: an omitted base now follows the remote default instead of
  local `main`.
- Anyone who relied on an omitted base including unpublished local commits
  from `main`: the implicit base is now the fetched remote commit.
- Anyone who relied on the implicit `git pull --rebase` of a behind base:
  base updates are now opt-in.
- Anyone whose local base was not checked out in a worktree and relied on the
  primary checkout being updated: the command now fails instead.
- Scripts that pass an explicit local branch base or `.`: unaffected. A
  remote-qualified, tag, or commit-ID base that 0.1.0 rejected is now accepted.
  Scripts that pass `--no-pull` with an omitted base keep suppressing updates,
  but the base now resolves to the remote default instead of local `main`.
- Anyone who relied on a new branch inheriting tracking from its base: new
  branches are now created with `--no-track`.
- Anyone who relied on `git plonk` discarding uncommitted changes in a
  completed worktree: such a worktree is now skipped, reported, and left on
  disk with its branch, while the rest of the sweep continues.
- Repositories whose default branch is not `main`, or whose principal remote
  is not `origin`: `git plonk` now judges completion against the default branch
  the principal remote advertises, rather than a stale `<remote>/HEAD` alias or
  local `main`.
- Scripts expecting checkouts beside a bare repository should use
  `~/.local/state/git-donkey/worktrees/{repo_remote_name}.worktrees/{branch}`
  or set `donkey.worktreesRoot`. See [worktree layouts](worktree-layouts.md).
- Repositories whose principal remote has no fetch refspec, as
  `git clone --bare` leaves it: `git donkey` now exits with code 2 and prints
  the `git config` command that adds one.

## Behaviour changes

| Area                             | 0.1.0                                                          | 0.2.0                                                                                                                                               |
| -------------------------------- | -------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| Omitted base                     | Local `main`, created from the remote when absent              | Principal remote's advertised default branch, fetched and resolved to a commit                                                                      |
| Base update                      | Prompted and rebased by default                                | No update unless `--pull-rebase` or `--pull-ff` is passed                                                                                           |
| Base not in a worktree           | Rebases the primary checkout onto the remote base              | Fails with exit code 1 when an opted-in update is needed and no worktree holds the base                                                             |
| Remote default unavailable       | Not applicable; the base was local `main`                      | Fails with exit code 1 and asks for an explicit base                                                                                                |
| Explicit base or `.`             | Selected as supplied                                           | Unchanged for a local branch; a remote-qualified branch, tag, or commit ID is now accepted                                                          |
| `--no-pull`                      | Suppressed the update prompt                                   | Accepted; selects the same no-update default                                                                                                        |
| New branch tracking              | Could inherit from the base via `branch.autoSetupMerge`        | Never inherits (`--no-track`)                                                                                                                       |
| Stack record at birth            | Not applicable                                                 | Records a branch cut from a non-trunk base that names a branch, but only when the remote `HEAD` alias is present; exits `1` if the write is refused |
| `git plonk` cleanup              | Removed completed worktrees with `git worktree remove --force` | Removes completed worktrees without `--force`; dirty ones are skipped and reported                                                                  |
| `git plonk --hard`               | Deleted local branches after a forced worktree removal         | Deletes local branches only after an unforced removal, so a skipped worktree keeps its branch                                                       |
| `git plonk` completion           | Matched issue and roadmap markers only                         | Offline markers and issue signals, GitHub merged-PR fallback, then opt-in gone upstream                                                             |
| `git plonk` trunk                | Read `<remote>/HEAD`, falling back to local `main`             | The fetched default branch the principal remote advertises                                                                                          |
| `git plonk --soft`               | Removed generated directories only                             | Unchanged                                                                                                                                           |
| Bare repository                  | `git donkey` and `git plonk` exited with code 2                | Both run; bare worktrees use `~/.local/state/git-donkey/worktrees/{repo_remote_name}.worktrees/{branch}`                                            |
| Worktree root                    | Always `../{repo}.worktrees`                                   | Main worktrees use `../{repo}.worktrees` and bare collections use the state directory. `donkey.worktreesRoot` overrides either default.             |
| Bare repository without a remote | Not supported                                                  | `git donkey` uses the anchor's local `HEAD` or an explicit base without fetching; enabled pull modes are rejected                                   |
| Remote without a refspec         | Remote branches silently looked absent                         | `git donkey` fails with exit code 2 and names the missing setting                                                                                   |

_Table 1: Behaviour changes between git-donkey 0.1.0 and 0.2.0._

### Omitted base selection

In 0.1.0 an omitted base meant local `main`, created from `<remote>/main` when
it was absent. In 0.2.0 a repository with a remote uses the default advertised
by the principal remote (the first configured remote, as before):

- The command reads the remote's advertised symbolic `HEAD` with
  `git ls-remote --symref <remote> HEAD`. The default branch need not be named
  `main`, and the remote need not be named `origin`.
- The advertised branch is fetched explicitly into
  `refs/remotes/<remote>/<branch>` using
  `+refs/heads/<branch>:refs/remotes/<remote>/<branch>`. This works when the
  configured fetch refspec is narrow, and does not trust a stale
  `refs/remotes/<remote>/HEAD` alias.
- The fetched ref is resolved to a commit, and the worktree is created from
  that commit with `--no-track`, so the new branch does not inherit tracking
  from the remote default branch.

Unpublished local commits and staged, unstaged, or untracked changes in the
primary checkout are not used as the implicit base.

### Explicit base forms

An explicit base that already worked keeps its meaning: a local branch name
still selects that branch, and `.` still selects the calling worktree's branch.
0.2.0 additionally accepts forms that 0.1.0 rejected:

- a remote-qualified branch such as `origin/main`, resolved to
  `refs/remotes/origin/main` when that ref exists;
- a tag or any other revision Git resolves to a commit, including a full or
  abbreviated commit ID.

A fully qualified `refs/` value is used as written, and a literal local branch
name takes precedence over a remote-tracking ref it might also spell. Only the
principal remote is fetched, so a ref belonging to another configured remote is
resolved as that fetch left it. A base that names neither a branch nor a commit
fails with exit code 1 and reports the supplied base once, without the doubled
remote prefix 0.1.0 printed.

### Base updates are opt-in

Fetching remote references still occurs, but 0.2.0 does not pull or rebase a
local base unless `--pull-rebase` or `--pull-ff` is passed. `--no-pull` remains
supported and explicitly selects the same no-update default. The three options
are mutually exclusive; combining any two exits with code 2 before repository
discovery or filesystem changes.

- `--pull-rebase` enables a confirmation prompt and runs
  `git pull --rebase` when the local base is behind its remote counterpart.
- `--pull-ff` enables the same prompt but runs
  `git pull --no-rebase --ff-only`, so divergent histories fail instead of
  being merged or rebased, regardless of configured pull preferences.

### Update scope and failure

An approved update runs only in the worktree recorded as holding the selected
local base. If the base is behind and no worktree holds it, the command fails
with exit code 1 instead of pulling into an unrelated branch in the primary
checkout. The error suggests checking out the base explicitly or omitting the
pull option.

The prompt defaults to no. Declining it, or running without an interactive
terminal, skips the update and creates the worktree from the unchanged base. If
the base is not behind, nothing happens and no prompt is shown. A local-only
base with no remote counterpart keeps the existing skip behaviour.

With an omitted base, an opted-in update may update the local default branch,
but the new feature branch still starts at the fetched remote commit. Supply
the local base explicitly, or use `.`, to include local commits after an
approved update.

### Unavailable remote defaults

If the default branch cannot be discovered on the principal remote, the remote
advertises no default branch, or the advertised branch cannot be fetched, the
command exits with code 1. When no default is advertised, the error asks for an
explicit base. There is no silent fallback to local `main`, the primary
checkout's branch, or other local work.

A base that exists neither locally nor on the remote also fails with exit code
1.

### Explicit bases and `.`

Explicit bases and `.` select the same branches as before. A named base picks
that branch, materializing a local tracking branch when the base exists only on
the remote. `.` picks the branch checked out in the calling working directory,
including when called from a linked worktree. If the requested branch already
exists locally or on the remote, it is reused with its existing tracking rules;
the base is used only when creating a new branch.

### Stack records for new branches

`git donkey` now writes a stack record at branch birth, when it creates a
branch from a non-trunk base that names a branch: four configuration keys in
the branch's own section — `branch.<branch>.stackParent`, `.stackBase`,
`.stackBaseRecordedFrom`, and `.stackBaseEvidence` — and the anchor ref
`refs/stack-bases/<encoded-branch>`, which keeps the boundary commit reachable
from `git gc`. The record is local to the clone; it is not pushed or fetched. A
branch created from the trunk is unaffected, and a branch created before this
change has no record and is not expected to. Readers treat a missing record as
ordinary, not an error. A base that does not name a branch — an explicit
revision such as `HEAD~2`, a tag, or an object ID — still creates the branch
successfully, but leaves it unrecorded.

The trunk is resolved without contacting the remote, and a base named
explicitly is qualified against `refs/remotes/<remote>/HEAD`. A repository
without that alias has no trunk to compare against, so a branch cut from an
explicit non-trunk base is created and left unrecorded;
`git remote set-head <remote> --auto` restores the alias, and until it is
restored `git wheresat` has to establish the boundary from the surviving
evidence.

Remove a record by hand with:

```shell
ENCODED_BRANCH="$(printf '%s' "$BRANCH" | sed -e 's/%/%25/g' -e 's|/|%2F|g')"
git update-ref -d "refs/stack-bases/$ENCODED_BRANCH"
git config --local --unset "branch.$BRANCH.stackParent"
git config --local --unset "branch.$BRANCH.stackBase"
git config --local --unset "branch.$BRANCH.stackBaseRecordedFrom"
git config --local --unset "branch.$BRANCH.stackBaseEvidence"
```

The encoding leaves a plain branch name with no `%` or `/` unchanged, so
`BRANCH=feature` still addresses `refs/stack-bases/feature`.

Unsetting the four keys individually is the removal the record's own writer
performs, and it leaves the rest of the branch section alone: a tracking branch
keeps its `remote` and `merge`, and any other setting of the branch survives.
`git config --local --remove-section "branch.$BRANCH"` is the shortcut for a
section that holds nothing but the record. The
[shared stack record](stack-records.md) design documents the full contract.

### git plonk cleanup policy

In 0.1.0 `git plonk` removed completed worktrees with
`git worktree remove --force`, so a completion marker on trunk was enough to
discard uncommitted work. In 0.2.0 cleanup is unforced:

- A completed worktree holding modified, staged, or untracked files is skipped
  and reported, and the sweep continues with the remaining worktrees, so one
  dirty candidate no longer abandons the clean worktrees behind it. Files
  ignored by `.gitignore` still do not protect a worktree, because Git's own
  removal rule ignores them.
- `--hard` keeps its meaning of "delete the matching local branch". Because the
  branch is deleted only after its worktree is removed, a skipped worktree
  keeps its branch.
- There is no force option in 0.2.0. Discarding uncommitted work stays a
  deliberate, separate action, such as `git worktree remove --force` followed by
  `git branch -D`.
- Each skipped worktree is listed under `Skipped worktrees:` with the reason it
  was left alone, and skips appear in `--dry-run` previews too.
- A local branch Git refuses to delete is reported under
  `Failed branch deletions:` instead of ending the sweep: the worktree has
  gone, the branch is reported neither as removed nor as skipped, and the
  remaining candidates are still processed. Such a run exits with status `1`,
  so a partial sweep is visible to scripts; a skip still leaves the status at
  `0`, because a skip is a reported decision.

Completion recognition is broader than 0.1.0's marker-only check. Issue,
df12-build roadmap, and legacy roadmap branch names are recognized offline;
issue branches also accept closing keywords, classic merge commits, and the
verbatim branch name. A branch no offline signal resolves can be completed by a
read-only GitHub merged-pull-request lookup when the principal remote is GitHub
and `gh` is installed; `--no-github` disables it. `--upstream-gone` opts in to
treating a deleted upstream as completion. A candidate no tier resolves is
listed under `Unverified worktrees:` and kept, and unverified worktrees, like
skips, leave the exit status at `0`. Each removal now names the signal that
justified it.

`git plonk --soft` is unchanged: it still removes generated directories only,
and never touches worktrees or branches. It cannot be combined with
`--no-github` or `--upstream-gone`, which judge completion.

Completion history now comes from the shared discovery described above: the
principal remote's advertised symbolic `HEAD`, fetched explicitly into
`refs/remotes/<remote>/<branch>`. A stale `<remote>/HEAD` alias is no longer
trusted, and there is no fallback to local `main`. This is the same trunk
`git donkey` bases new worktrees on, so the two commands cannot disagree about
which branch is the repository's trunk.

For the current bare default and the override for existing collections, see
[worktree layouts](worktree-layouts.md). The following describes version 0.2.0.

Both commands resolve one shared layout. In a bare repository the worktree root
is `~/.local/state/git-donkey/worktrees/{repo_remote_name}.worktrees`. The name
comes from the last component of the first remote URL, with `.git` removed.
When no usable remote URL exists, it uses the parent directory name of the bare
repository. Name collisions are accepted for now. Repositories with a main
worktree keep `../{repo}.worktrees`. An explicit `donkey.worktreesRoot` setting
still overrides either default.

A remote-less bare repository can create a worktree from its local `HEAD` or an
explicit base without principal-remote lookup, fetch-refspec checking or
fetching. Pull modes require a remote and are rejected with exit code 2 for
this local-only workflow. `git plonk` continues to require a remote.

## New comparison commands

0.2.0 adds `git incoming` (`git in`) and `git outgoing` (`git out`), which
preview branch movement before pulling or pushing. Both are new commands with
no 0.1.0 equivalent; they use Git branches in place of Mercurial bookmarks:

- `git incoming` and `git in` show commits reachable from the comparison ref
  and not reachable from `HEAD`; the commits a pull would bring in.
- `git outgoing` and `git out` show commits reachable from `HEAD` and not
  reachable from the comparison ref; the commits a push would send.

### Default comparison ref

When no ref is provided, both commands compare against the current branch's
configured upstream, such as `origin/feature/foo`:

```shell
# Show commits that would be pulled from the upstream
git incoming
git in

# Show commits that would be pushed to the upstream
git outgoing
git out
```

If no upstream is configured, the command exits with code `2` and explains how
to set an upstream or pass an explicit ref.

### Explicit comparison refs

An explicit ref overrides the upstream for one run:

```shell
git incoming origin/main
git outgoing origin/release/1.2
```

### Fetching

Remote-backed comparison refs, whether written as `origin/main` or in canonical
`refs/remotes/origin/main` form, are fetched before the comparison by default.
The fetch updates the shared remote-tracking ref, so a later `--no-fetch` run
compares against the newly fetched state. Pass `--no-fetch` to compare against
the currently known local tracking ref without contacting the remote:

```shell
git incoming --no-fetch
git outgoing origin/main --no-fetch
```

Local refs such as `main` are never fetched.

### Exit codes

Codes `0` and `1` follow Mercurial's documented behaviour for these commands,
while `2` is git-donkey's own code for a command that could not run:

- `0` means matching commits were found and printed.
- `1` means no matching commits were found.
- `2` means the command could not run, such as when no upstream is configured
  and no explicit ref was supplied, a configured upstream cannot be resolved,
  or when the fetch or comparison failed, so automation never mistakes a fetch
  failure for "no changes".

The [users' guide](users-guide.md#git-incoming-and-git-outgoing) documents the
full command usage, including the console-script aliases.

## New replay-boundary command

0.2.0 adds `git wheresat`, which answers where a stacked branch should be
replayed onto after the pull request below it was squash-merged, so the branch
no longer carries its parent's commits as its own. It has no 0.1.0 equivalent,
and `git rebase --onto` is not one: that command names the destination but not
the starting point, and recovering the starting point is the whole of what a
squash merge destroyed. `git donkey` records the boundary when it creates a
branch, `git plonk` leaves a tombstone when it sweeps the merged parent, and
`git wheresat` reads what survived:

```shell
# Ask where this branch should be replayed onto
git wheresat

# Ask about another branch, or name the parent pull request
git wheresat --branch issue-123-fix
git wheresat --parent owner/repo#123

# Print the machine-readable envelope
git wheresat --json
```

It exits `0` when it established a boundary, `1` when the evidence refused one
and the report names the check that refused it, `2` for a usage or environment
error, and `3` when the repository or the forge could not answer a question the
procedure asked. A missing or unusable GitHub credential is `3` rather than
`2`, because the credential is the forge's evidence: a run that cannot read it
cannot tell whether a parent pull request exists rather than knowing that none
does. Statuses `1` and `3` are deliberately different: a refusal is an answer,
and a question that went unanswered is not one, so automation never mistakes an
unreadable repository for a branch that need not move. `--json` prints a
versioned envelope on every status, `2` and `3` included, so a script never has
to parse prose to find out what happened.

Without `--record` a run changes no branch, worktree, index, or stack record.
The refs it writes are its own, under `refs/wheresat/`: a fetched parent head
is cached at `refs/wheresat/parent-head/<owner>/<repository>/<number>` and can
remain there for later runs, and a boundary ref is retained at
`refs/wheresat/boundary/<branch>` when nothing else reaches the boundary, so a
later `git gc` cannot collect an answer the report has already given.
`--record` refreshes the branch's
[stack record](#stack-records-for-new-branches) instead of only reading it, and
never invents one for a branch nobody recorded.

The [users' guide](users-guide.md#git-wheresat) documents the command's options
and output, and the
[boundary-recovery design](squash-restack-boundary-recovery.md) specifies the
evidence model the answer rests on.

## Command migration

The examples below show the 0.1.0 command and the 0.2.0 equivalent.

Before (0.1.0):

```shell
# Branch from local main; prompt to pull --rebase when main is behind
git donkey feature/foo

# Branch from local main without the update prompt
git donkey feature/foo --no-pull

# Branch from an explicit local base; prompt to update it
git donkey feature/foo release/1.2
```

After (0.2.0):

```shell
# Branch from the fetched remote default; no pull, rebase, or prompt
git donkey feature/foo

# Spell out the no-update default explicitly
git donkey feature/foo --no-pull

# Use local main, as 0.1.0 did, and opt in to the update prompt
git donkey feature/foo main --pull-rebase

# Select the calling worktree's branch and opt in to the update prompt
git donkey feature/foo . --pull-rebase

# Use an explicit base with a fast-forward-only update prompt
git donkey feature/foo release/1.2 --pull-ff
```

When an explicit local base is behind and is not checked out in any worktree,
enabling a pull mode makes the command exit with code 1. Omitting the pull
option still creates the worktree from the unchanged local base.

### git plonk

Before (0.1.0):

```shell
# Removed every completed worktree, dirty or not
git plonk

# Removed them and deleted their local branches
git plonk --hard
```

After (0.2.0):

```shell
# Removes completed clean worktrees; dirty ones are reported and kept
git plonk

# Makes the same decisions, and deletes branches for removed worktrees only
git plonk --hard

# Previews the same decisions, including which worktrees would be skipped
git plonk --dry-run
```

A completed worktree with uncommitted or untracked files needs no workaround:
it is left alone, and listed under `Skipped worktrees:` with the reason.
Resolve the changes deliberately, then re-run to collect the worktree and, in
hard mode, its branch.

## Further reading

- [Users' guide](users-guide.md) documents the current command surface.
- [Default-base and pull-mode design](default-base-and-pull-modes.md) records
  the discovery, preservation, and verification contracts.
- [Plonk cleanup policy](plonk-cleanup-policy.md) records the removal policy
  `git plonk` applies to completed worktrees.
- [Worktree layouts](worktree-layouts.md) records where worktrees are created,
  including in a bare repository collection.
