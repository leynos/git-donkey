# git-donkey Users' Guide

## Command overview

git-donkey ships Git subcommands, exposed as console entrypoints. Git invokes
these as `git <subcommand>` when `git-<subcommand>` is available on the `PATH`.

- `git donkey` (`git-donkey`) creates linked worktrees for branch-based work.
- `git track` (`git-track`) fetches the first remote and switches to or creates
  a tracking branch.
- `git incoming` (`git-incoming`) and `git in` (`git-in`) show commits that
  would be pulled from the current branch's upstream.
- `git outgoing` (`git-outgoing`) and `git out` (`git-out`) show commits that
  would be pushed to the current branch's upstream.
- `git fafo` (`git-fafo`) scaffolds and publishes a new GitHub repository from
  a template.
- `git plonk` (`git-plonk`) removes completed, clean worktrees or generated
  directories from worktrees created by `git donkey`, and reports any completed
  worktree it leaves in place.
- `git wheresat` (`git-wheresat`) prints a stacked branch's replay boundary:
  the old base its own commits sit on, which a rebase passes as its upstream
  argument while rebasing onto the target, so work already landed in the trunk
  is dropped. It moves no branch and no worktree. Without `--record` the only
  refs it adds are evidence refs under `refs/wheresat/`; a run given `--record`
  also refreshes the branch's [stack record](#stack-records-at-branch-birth),
  which may recreate that record's `refs/stack-bases/<encoded-branch>` anchor
  ref.
- `git donkey-template` (`git-donkey-template`) displays and creates the
  template directory for the current repository.
- `git scratch` (`git-scratch`) manages manifested scratch tasks and their
  retention review.

## Scratch sidecars

`git scratch` keeps task data together in a visible sibling directory. The
default root is `${WORKTREE_PATH}.scratch` when `WORKTREE_PATH` is set, or the
current repository path with `.scratch` appended. Pass `--root PATH` to
override it. Relative paths may include `..`. The tool rejects symlinks even
before a `..` component. The tool records each task in `scratch.toml` and
prints its expiry when created. The default lifetime is 48 hours.

```shell
git scratch create experiments issue-42-probe \
  --purpose "Reproduce issue 42"
git scratch audit
git scratch inventory ~/Projects
```

A `migrate` source may be relative and may contain `..`, as in
`git scratch migrate evidence old-log ../loose.log --purpose "Build log"`. No
component of the path, before or after a `..`, may be a symbolic link, and
every component must exist. The source is then moved from the path with each
`..` collapsed. `--root` collapses `..` under the same rule about links.
`inventory` only reads: it follows the directory as Linux resolves it, links
included, and lists entries under the supplied spelling.

Categories are `active`, `recovery`, `evidence`, `experiments` and `cache`.
Cache data must be reproducible. Recovery data needs a verification record. Use
`migrate` for one classified source item, and `update` to change metadata or
promote its retention category. Audit reports unclassified paths as well as
manifested tasks. Read the audit and resolve unknown ownership before changing
or removing data. Migrate a standalone checkout as a whole. Moving its `.git`
file or directory separately would break the checkout and is refused. Scratch
writes require Linux directory descriptors exposed by `/proc/self/fd`.

An update that keeps the category changes only `scratch.toml`. It does not look
at the task's contents, so symlinks, mounts, special files and running
processes do not refuse it, and `--reviewed-pid` has no effect. `--to` naming
the current category is such an update. `scratch.toml` itself must be a regular
file.

Promotion to another category, migration and cleanup inspect the whole tree.
They refuse symlinks, mounts and special files (FIFOs, sockets and devices)
anywhere inside it, whether or not a link stays within the task. A task or
source holding paths longer than 4,095 bytes cannot be inspected and is
refused; shorten the paths first, by moving the deep part up for instance. A
promoting update ignores only its own handle to the task directory. Other open
files and working directories inside the task block it. Stop other writers
first.

Promotion renames the task directory before atomically replacing its manifest.
If interrupted between these steps, stop other writers and check the manifest's
retention category against both locations. If it still names the original
category and that location is vacant, move the whole directory back there
before retrying. If ownership or either location is uncertain, preserve both
and investigate before making changes.

Cleanup is a reviewed operation. `git scratch clean CATEGORY TASK` prints a
preview and confirmation token. Inspect the task and its ownership, recovery
value and dependencies, then repeat with `--confirm TOKEN`. Recovery data also
requires `--authorize-recovery`. Expiry prompts review and does not by itself
authorize deletion. Git repositories remain for manual review. Process checks
are best-effort, and the command does not stop processes. Linux procfs,
including readable `mountinfo`, must be available for these checks. Stop
writers before migrating or cleaning data. Migration records a best-effort
snapshot of the source, so ongoing writes can make the captured state
inconsistent.

A permission error while inspecting a same-user process blocks `migrate`,
`update --to` another category and `clean`. So does a process whose open file
or working directory has a path longer than 4,095 bytes, when device and inode
cannot show whether it is in the task: Linux cannot report such a path. It
blocks as a user of the task if it holds something scanned there. It is ignored
if something was scanned and none of it is on the entry's device. In every
other case, including a scan that found nothing, its inspection is incomplete.
The scan does not enter a mount; a mount in the task is refused in its own
right, and `--reviewed-pid` cannot waive that refusal. After manually checking
that a process reported as incompletely inspected is unrelated, pass
`--reviewed-pid PID` to record that review. Repeat the option for each process
and on every command invocation, including both the cleanup preview and
confirmation. Recheck each PID before using it again. The option does not waive
known process activity, and inspection remains best-effort.

A systemd user session needs no such review for its own two processes, the user
manager (`systemd --user`) and its helper `(sd-pam)`, although Linux denies
most of what they hold. `git scratch` asks systemd which process is the manager
of `user@UID.service`, and passes over only the denied entries of that process
and of the one `(sd-pam)` that belongs to it. Anything either can be seen to
use still blocks. A process that merely has one of those names is reported as
usual, and so is each of the two when it cannot be recognized: with no systemd,
in most containers, when `systemctl` fails, or when two processes pass for
`(sd-pam)` or a running process cannot be identified. One case is not detected:
after the real helper has exited, a process of that name left in the manager's
session is taken for it. Putting one there takes a deliberate change to the
account's own systemd configuration, such as generators of its own, or root.

**`git scratch` cannot see the files that the user manager holds.** A unit can
leave a task's files with the manager: through its file descriptor store, a
path unit or socket unit that watches or listens in the task, or output
redirected to a file there. Stop such units before cleaning, migrating or
promoting the task. Stopping is not always enough: a service with
`FileDescriptorStorePreserve=yes` keeps its file descriptor store after it
stops, until the unit is removed or the manager exits. For a service that
preserves its store, stop it and then also run
`systemctl --user clean --what=fdstore SERVICE`.

Cleanup takes Linux read leases and one descriptor per ordinary file. It
temporarily clears file write-permission bits before leasing, which blocks
ordinary unprivileged writers that honour filesystem permissions, including
after a lease break or expiry. Multiply-linked files and files with set-user-ID
or set-group-ID bits are refused. On normal errors, permissions are restored
for retained files. Abrupt termination can leave retained files read-only. This
protection assumes writers cannot deliberately change permissions or replace
paths. Stop writers and inspect the sidecar again after a failed cleanup. If
another entry occupies the original name during rollback, the retained task
remains under the category's private `.retiring-*` directory. Preserve both
copies and verify ownership before restoring the original.

### Retiring a task that holds links

Virtual environments and uv caches contain symlinks, so cleanup refuses a task
that holds them. Uv caches also hold `.git` marker files, which are reported as
Git worktree registrations. Remove only what can be regenerated, then clean the
rest:

1. Run `git scratch clean CATEGORY TASK` and read the blockers. Confirm that
   ownership has ended and that no process uses the task.
2. Before removing anything, find every mount at or below the task. The blocker
   list shows at most five paths of each kind, so it is not a complete list of
   mounts, and `find -type l` and `rm --one-file-system` do not catch them all:
   a bind mount from the same filesystem has the same device. In Bash, with
   `task` set to the task directory:

   ```shell
   if dir=$(realpath -e -- "$task") &&
     targets=$(findmnt -rno TARGET) && [ -n "$targets" ] &&
     found=$(printf '%s\n' "$targets" | while IFS= read -r target; do
       printf -v target '%b' "$target"
       case "$target/" in "$dir"/*) printf '%s\n' "$target" ;; esac
     done | LC_ALL=C sort -r)
   then
     if [ -n "$found" ]; then printf '%s\n' "$found"; else echo "no mounts remain"; fi
   else
     echo "mounts not checked: do not remove anything" >&2
   fi
   ```

3. Unmount each path it prints, in the order printed (deepest first), and run it
   again. Go on only when it prints `no mounts remain`. Silence, an error or
   anything else means do not remove. Leave the task in place if a mount cannot
   be removed.
4. Only then review each directory that holds a blocker and remove it. Remove a
   uv cache with `uv cache clean --cache-dir DIRECTORY`. Remove a virtual
   environment or similar build output by deleting its directory by hand, for
   example `rm -r TASK_DIRECTORY/venv`. Both delete whatever is mounted below
   the directory.
5. Check that no link remains with `find TASK_DIRECTORY -type l`.
6. Preview again, then repeat with `--confirm TOKEN`.

Removing files by hand is as final as `git scratch clean`, so it needs the same
authority. Keep anything that cannot be regenerated, and leave a task in place
when its ownership is uncertain.

A refusal lists at most five paths of each kind, sorted by name, and then
counts the rest, so preview again after each removal. Every blocking process ID
is listed. In the preview report, `blockers_total` and `git_state_total` give
the full number of entries behind the `blockers` and `git_state` lists.

Invalid command syntax produces a Cyclopts diagnostic and exit status 2.
Operational failures produce JSON on standard error. The `error_kind` field
distinguishes safety refusals, filesystem errors, Git errors and arithmetic
overflow. The `error` string describes the refusal, including any observed
dependencies that block migration or removal.

Scratch timing is off by default. To log storage outcomes and elapsed times to
standard error from the installed Python environment, use this wrapper with the
same arguments as `git scratch`.

```python
import logging
from git_donkey import observability, scratch

handler = logging.StreamHandler()
handler.setFormatter(
    logging.Formatter(
        "%(message)s %(operation)s %(outcome)s %(duration_seconds)s %(result)s",
        defaults={
            "operation": "-",
            "outcome": "-",
            "duration_seconds": "-",
            "result": "-",
        },
    )
)
logging.basicConfig(level=logging.INFO, handlers=[handler])
observability.set_recorder(observability.LoggingRecorder(logging.getLogger("scratch")))
scratch.main()
```

The same wrapper shows why the systemd user manager and its `(sd-pam)` helper
were, or were not, left for review. Each inspection that has to ask logs one
`Scratch user manager` line, which ends in one of these words. It names no
process, path or command line.

- `recognized`: both processes were recognized.
- `no_systemctl`: there is no `/usr/bin/systemctl` or `/bin/systemctl`.
- `query_failed`: `systemctl` failed, timed out or could not be run.
- `answer_unusable`: the answer did not describe a running unit for the account.
- `manager_unconfirmed`: the process that systemd named did not match.
- `helper_unconfirmed`: the manager matched, but no single process passed for
  its helper, or a running process could not be identified.

Apart from `recognized`, each leaves the unrecognized processes in the report
as before.

## Installation and manual pages

Install the commands and their manual pages into an isolated uv tool
environment:

```shell
uv tool install git-donkey
```

Released versions are published to PyPI and, with identical bytes, to the tag's
GitHub Release. To verify a downloaded wheel, use GitHub CLI 2.102.0 or newer.
This example uses the stable `v1.2.3` tag. A pre-release tag may produce a
differently spelled wheel filename, so verify the file the download actually
produced:

```shell
gh release download v1.2.3 --repo leynos/git-donkey --pattern 'git_donkey-*'
gh release download v1.2.3 --repo leynos/git-donkey --pattern '*.attestations.jsonl'
gh attestation verify git_donkey-1.2.3-py3-none-any.whl \
  --repo leynos/git-donkey \
  --signer-workflow leynos/git-donkey/.github/workflows/release.yml
```

The command verifies the file against the repository's attestation store. The
release also carries a combined attestation bundle covering every published
file. For an offline check, download the trusted roots while still online,
transfer them with the bundle, and pass both to the verifier:

```shell
gh attestation trusted-root > trusted_root.jsonl
for bundle in git-donkey-v1.2.3-*.attestations.jsonl; do
  gh attestation verify git_donkey-1.2.3-py3-none-any.whl \
    --repo leynos/git-donkey \
    --signer-workflow leynos/git-donkey/.github/workflows/release.yml \
    --bundle "${bundle}" \
    --custom-trusted-root trusted_root.jsonl && break
done
```

For an unreleased source checkout, run `uv tool install .` from the repository
root instead. The wheel includes a section-one manual for every console script:
`git-donkey(1)`, `git-track(1)`, `git-fafo(1)`, `git-plonk(1)`,
`git-wheresat(1)`, `git-donkey-template(1)`, `git-incoming(1)`, `git-in(1)`,
`git-outgoing(1)`, and `git-out(1)`.

### Installation layout

The build generates the pages from the reStructuredText sources in `docs/man/`
and stores them in the wheel's standard data directory:

```plaintext
git_donkey-<version>.data/data/share/man/man1/<command>.1
```

A wheel installer places these files under the installation environment's data
prefix, normally `<environment>/share/man/man1/`. For `uv tool install`, the
result is:

```plaintext
<uv-tool-dir>/git-donkey/share/man/man1/git-donkey.1
<uv-tool-dir>/git-donkey/share/man/man1/git-track.1
<uv-tool-dir>/git-donkey/share/man/man1/git-fafo.1
<uv-tool-dir>/git-donkey/share/man/man1/git-plonk.1
<uv-tool-dir>/git-donkey/share/man/man1/git-wheresat.1
<uv-tool-dir>/git-donkey/share/man/man1/git-donkey-template.1
<uv-tool-dir>/git-donkey/share/man/man1/git-incoming.1
<uv-tool-dir>/git-donkey/share/man/man1/git-in.1
<uv-tool-dir>/git-donkey/share/man/man1/git-outgoing.1
<uv-tool-dir>/git-donkey/share/man/man1/git-out.1
```

Use `uv tool dir` to discover the tool directory rather than assume a
particular home-directory layout. This also respects a configured `UV_TOOL_DIR`.

### Reading the installed pages

With man-db on Linux, read an installed page directly without creating symlinks:

```shell
man -l "$(uv tool dir)/git-donkey/share/man/man1/git-donkey.1"
```

Alternatively, select the tool environment's manual directory explicitly:

```shell
man -M "$(uv tool dir)/git-donkey/share/man" git-plonk
```

These commands require a manual-page viewer on the host. Building and
installing the Python package do not require `man`, `groff`, or Pandoc.

### User-manpath discovery

The package installs pages inside its environment; it does not publish them to
`$XDG_DATA_HOME/man`, modify `MANPATH`, or run a post-install hook. Therefore,
`man git-donkey` alone may not find the installed page.

The separate [uv-tools-manpage-discover] tool links the manual pages of
installed uv tools into the user manpath. This package neither implements nor
depends on it; its [user guide][manpage-helper-guide] describes it in full. It
is not published on PyPI, so install it from its repository:

[uv-tools-manpage-discover]: https://github.com/leynos/uv-tools-manpage-discover
[manpage-helper-guide]: https://github.com/leynos/uv-tools-manpage-discover/blob/main/docs/users-guide.md

```shell
uv tool install git+https://github.com/leynos/uv-tools-manpage-discover.git
```

Preview the links, then create them:

```shell
uv-tools-manpage-discover --dry-run
uv-tools-manpage-discover
```

The links go below `${XDG_DATA_HOME:-$HOME/.local/share}/man`, in `man1` for
these commands. `man` usually finds `~/.local/share/man` when `~/.local/bin` is
on `PATH`. If `XDG_DATA_HOME` or `--man-dir` selects another directory, add it
to the front of `MANPATH`. This keeps any existing value; when there is none,
the trailing colon keeps the default search path:

```shell
export MANPATH="/path/to/man:${MANPATH:-}"
man -w git-track
```

The helper never overwrites a page. When another file already holds a page's
name, or two tools provide the same page, it reports a `conflict`, leaves that
page alone, links the others, and exits with status 1.

Run `uv-tools-manpage-discover` again after installing, upgrading or
uninstalling a tool. A new page needs a link, and an uninstalled tool leaves
dangling links until the next run removes them. The helper removes only links
that it recorded and that still point where it left them, and only in the
directory that it is run for: repeat the same `--man-dir` or `XDG_DATA_HOME` on
every run.

`uv tool uninstall git-donkey` removes the tool environment and its manual
pages. It does not remove user-manpath links; rerun the helper for that.

Contributor build and validation details appear in the
[manpage packaging design](manpages-design.md).

## git donkey

Create a linked worktree at `../{repo}.worktrees/{branch}`, a sibling of the
main worktree. When no base is specified, the command discovers the default
branch advertised by the principal remote and creates the new branch from its
fetched remote commit. The principal remote is the first configured remote,
preserving the existing selection rule. The default branch need not be named
`main`, and the remote need not be named `origin`.

The command fetches remote references but does not pull, rebase, or prompt to
update a local base by default. Unpublished local commits and uncommitted
changes in the primary checkout are not used as the implicit base. An
unavailable remote default produces an error asking for an explicit base; the
command never silently falls back to local `main`.

A named base selects that branch, `.` selects the branch checked out in the
calling working directory, including when called from a linked worktree, and a
remote-qualified base such as `origin/main` selects that remote-tracking ref. A
base may also be a tag or any revision Git resolves to a commit, so the remote
tip can be named explicitly even when the local branch is stale.

An explicit base is interpreted in this order:

1. a fully qualified `refs/` value is used as written, and a canonical ref
   that does not exist is rejected rather than resolved through another
   namespace. The ref component of an expression such as
   `refs/remotes/origin/main~1` must exist for the same reason;
2. otherwise a literal local branch name keeps its own meaning;
3. otherwise a configured `<remote>/<branch>` whose remote-tracking ref exists
   is used;
4. otherwise Git resolves the value to a commit, including a tag, an
   abbreviated commit ID, and an expression such as `HEAD~2`.

Revision expressions resolve in the calling checkout, so `HEAD~2` names the
caller's history even when the command runs from a linked worktree. Only the
principal remote is fetched, so a ref belonging to another configured remote is
resolved as that fetch left it. A base that names neither a branch nor a commit
exits with code 1 and reports the supplied base once, without repeating a
remote the caller already supplied.

Existing local or remote feature branches are reused with their existing
tracking rules; the base is used only when creating a new branch. If the
worktree path already exists or the branch is already checked out elsewhere,
the command exits with a ⚔️ conflict message.

### Bare repositories and the worktree root

`git donkey` also runs in a bare repository whose checkouts are all linked
worktrees, such as a collection that keeps `bare.git` beside a `worktrees`
directory. It can be invoked from any linked worktree or from the bare
directory itself. By default, new worktrees are created under
`~/.local/state/git-donkey/worktrees/{repo_remote_name}.worktrees/{branch}`.
The repository name comes from the last component of the first remote URL, with
`.git` removed. When there is no remote URL, it uses the parent directory name
of the bare `.git` directory, or `.git` if that name is unavailable. Name
collisions are possible and accepted for now. This root is separate from
directories a session manager maintains.

A bare repository with no remotes can still create a worktree from its local
`HEAD`, or from an explicit base. In that case `git donkey` does not fetch or
offer pulls. Explicit pull requests via `--pull-ff` or `--pull-rebase` exit
with status 2. The caller must be on a branch, even in the bare directory. A
linked checkout on a branch can use the bare repository's detached `HEAD`
commit as its default base. Bare repositories with a remote keep the
fetch-refspec check below.

Set `donkey.worktreesRoot` to choose a different directory in either kind of
repository. A relative value is resolved against the main worktree, or against
the bare repository when there is no main worktree:

```shell
git config donkey.worktreesRoot ../donkeys
```

`git plonk` resolves the same directory, so the state directory must hold only
worktrees `git plonk` may remove. Changing the value does not move existing
worktrees. `git plonk` still requires a remote even when `git donkey` can use
local `HEAD` without one.

When a principal remote is configured, it must have a fetch refspec, which
`git clone --bare` does not configure. Without one `git donkey` exits with code
`2` and prints the `git config` command that adds it, because remote branches
could not otherwise be found and reused. A bare repository with no remotes has
no fetch-refspec requirement. The [worktree layout design](worktree-layouts.md)
records the reasoning.

```shell
# Create from the principal remote's default branch without updating checkouts

git donkey feature/foo

# Use the calling worktree's local branch, including its local commits

git donkey feature/foo .

# Create from a specific base without pulling it

git donkey feature/foo release/1.2

# Start from the fetched remote tip even when local main is stale

git donkey feature/foo origin/main

# Start from a tag or a commit

git donkey feature/foo v1.2.0
git donkey feature/foo 4f3c2a1

# Enable the existing confirmation workflow for pull plus rebase

git donkey feature/foo release/1.2 --pull-rebase

# Enable the same workflow, permitting only a fast-forward update

git donkey feature/foo release/1.2 --pull-ff
```

Options:

- `--pull-rebase` enables a prompt to run `git pull --rebase` when the local
  base is behind its remote counterpart.
- `--pull-ff` enables that prompt using `git pull --no-rebase --ff-only`.
  Divergent histories fail rather than being merged or rebased, regardless of
  configured pull preferences.
- `--no-pull` remains supported for compatibility and explicitly selects the
  new default behaviour. Fetching remote references still occurs.

These three options are mutually exclusive. A declined prompt, or a
non-interactive terminal, skips the update as before. A local-only base has no
remote update to perform. An approved update runs only in the worktree holding
the selected local base; if that branch is not checked out, the command fails
rather than updating an unrelated primary-checkout branch.

With an omitted base, an enabled pull option may update the corresponding local
default branch, but the new feature branch still starts at the remote commit. A
base qualified by the principal remote, such as `origin/main`, behaves the same
way: the local branch of the same name may be updated, while the new branch
still starts at the remote-tracking commit. A base qualified by another
configured remote is resolved from its remote-tracking ref without updating a
local branch. A tag or commit base also has no local branch to update, so it
neither prompts nor updates. Supply the local base explicitly, or use `.`, to
include local commits after an approved update.

The [default-base and pull-mode design](default-base-and-pull-modes.md) records
the discovery, preservation, and verification contracts. The
[0.2.0 migration guide](v0-2-0-migration-guide.md) documents the behaviour
changes for users upgrading from 0.1.0, and the
[0.3.0 migration guide](v0-3-0-migration-guide.md) those for users upgrading
from 0.2.0. The [0.3.1 migration guide](v0-3-1-migration-guide.md) covers
`git scratch` alone.

### Template Overlays

After creating the worktree, `git donkey` automatically applies template
overlay files if a template directory exists for the repository. Template
directories are stored under the platform-specific user data directory for
git-donkey:

```plaintext
<user-data-dir>/git-donkey/template/<repo-url-slug>
```

The slug format is `<slugified-text>-<adler32-checksum>`, where the checksum
provides collision resistance while the slugified text remains human-readable.

Use `git donkey-template` within a repository to display and create the
template directory path:

```shell
cd ~/projects/myrepo
git donkey-template
# Template directory: /path/to/user-data/git-donkey/template/myrepo-a1b2c3d4
```

When a template exists, all files from the template directory are copied into
the newly created worktree. If a file already exists in the worktree, a warning
is issued, but the file is overwritten. This design allows maintaining
per-repository configuration files (such as `.editorconfig`,
`.vscode/settings.json`, or project-specific configurations) and automatically
applying them to all new worktrees.

Example template structure:

```plaintext
<user-data-dir>/git-donkey/template/
  myrepo-a1b2c3d4/
    .editorconfig
    .vscode/
      settings.json
    config/
      local.json
```

On other platforms, the template directory follows the platform's conventions
for user data storage (e.g., `~/.local/share/git-donkey/template` on Linux or
`~/Library/Application Support/git-donkey/template` on macOS).

### Stack records at branch birth

When `git donkey` creates a branch from a base that is not the trunk — neither
the base ref nor the commit it resolved to is the trunk's — it writes a stack
record at the moment of birth. The record is four configuration keys in the
branch's own section — `branch.<branch>.stackParent`, `.stackBase`,
`.stackBaseRecordedFrom`, and `.stackBaseEvidence` — together with the anchor
ref `refs/stack-bases/<encoded-branch>`, which keeps the boundary commit
reachable from `git gc`. `stackBase` and `stackBaseRecordedFrom` are both the
commit the new branch was created at, `stackBaseEvidence` is
`stack-record-birth`, and `stackParent` names the base branch it was selected
from as `v1:branch:<name>`.

`<encoded-branch>` is the branch name written as one ref path component: `%`
becomes `%25`, then `/` becomes `%2F`. A branch named `feature/child` therefore
has its anchor at `refs/stack-bases/feature%2Fchild`, which is one ref rather
than a ref nested under a directory another branch's anchor could need. Any
other character is unchanged, so `issue-123-fix` keeps its name.

A branch created from the trunk is not recorded, whatever it is named. That is
deliberate: a record would make it look stacked, and would offer a boundary for
a branch that never had a parent.

A base that is not a branch is not recorded either. An explicit base may be a
tag, an object ID, or a revision expression such as `HEAD~2`, and none of those
is a name the record's parent grammar — the branch grammar — can hold. The
branch is still created, from the commit the base resolved to; it is simply not
recorded, the same as a branch created from the trunk.

Recording compares the base against the trunk from local refs only, and an
explicit base is qualified against the remote's own
`refs/remotes/<remote>/HEAD` alias rather than the advertised default. A
repository carrying no such alias therefore has no trunk to compare against:
the branch is still created, and is simply left unrecorded, even when its base
is a reachable non-trunk branch. `git wheresat` then establishes that branch's
boundary from the surviving evidence, and `git remote set-head <remote> --auto`
restores the alias for the branches created afterwards.

The record is written after the branch exists, so a store that refuses it
leaves the branch in place and stops the run with status `1`, reporting that
the branch was created but its stack record was not written. The template
overlay is still applied to the worktree before the refusal is re-raised, so a
worktree left behind is set up as a successful run would have left it; the run
does not print the line reporting the worktree as created, but the branch is
usable. Only its birth boundary is unrecorded, and `git wheresat` has to
establish one from the surviving evidence instead.

Writing the record changes nothing about tracking — the new branch is still
created with `--no-track` and inherits nothing. The record is local to one
clone, because neither the configuration keys nor the anchor ref are pushed or
fetched, and `git plonk` already turns it into a tombstone when it deletes the
branch (see [`git plonk`](#git-plonk)); `git wheresat` treats it as boundary
evidence. Its value today is that the boundary commit observed at birth is
preserved rather than reconstructed by forensics. The
[shared stack record](stack-records.md) design documents the full contract.

## git track

Fetch the first remote, then switch to or create a tracking branch from
`remote/branch`. If the local branch already exists, `git track` checks it out
and merges from the remote branch. If the remote branch does not exist, it
suggests close matches.

```shell
# Switch to an existing local branch and update it

git track feature/foo
```

## git incoming and git outgoing

Preview branch movement before pulling or pushing. These commands intentionally
match the core Mercurial `incoming` and `outgoing` semantics while using Git
branches in place of Mercurial bookmarks:

- `git incoming` and `git in` show commits reachable from the comparison ref
  and not reachable from `HEAD`.
- `git outgoing` and `git out` show commits reachable from `HEAD` and not
  reachable from the comparison ref.

When no ref is provided, the comparison ref is the current branch's configured
upstream, such as `origin/feature/foo`. If no upstream is configured, the
command exits with code `2` and explains how to set an upstream or pass a ref.

```shell


# Fetch the upstream remote and show commits that would be pulled

git incoming
git in


# Fetch the upstream remote and show commits that would be pushed

git outgoing
git out
```

Pass an explicit ref to compare against something other than the current
branch's upstream:

```shell
git incoming origin/main
git outgoing origin/release/1.2
```

By default, remote-backed comparison refs are fetched before comparison. Use
`--no-fetch` to compare against the currently known local tracking ref without
contacting the remote:

```shell
git incoming --no-fetch
git outgoing origin/main --no-fetch
```

Return codes `0` and `1` follow Mercurial's documented behaviour for these
commands, while `2` is git-donkey's own code for a command that could not run:

- `0` means matching incoming or outgoing commits were found and printed.
- `1` means no matching commits were found.
- `2` means the command could not run, such as when no upstream is configured
  and no explicit ref was provided, a configured upstream cannot be resolved,
  or when the fetch or comparison failed, so automation never mistakes a fetch
  failure for "no changes".

## git fafo

Scaffold and publish a new GitHub repository.

```shell
# Create a new Python repository named demo-repo

git fafo demo-repo python
```

```shell
# Create an empty repository named demo-repo

git fafo demo-repo
```

Requirements:

- `git`
- `copier`, when scaffolding from a language template
- A GitHub token (`GITHUB_TOKEN` or `GH_TOKEN`) _or_ an interactive terminal
  for device flow

Repository creation is handled via the github3.py API, so the token must have
`repo` scope for private repositories or standard access for public ones. If no
token is available, `git fafo` starts an OAuth device flow using loctocat and
the default OAuth client ID `Ov23liD2cKOAh7xmpXKR`. Override the client ID by
setting `GIT_DONKEY_GITHUB_CLIENT_ID`, then follow the prompt to enter the code
at `https://github.com/login/device`. The access token is stored at
`~/.config/git-donkey/github-token`. Override the path with
`GIT_DONKEY_CREDENTIALS_FILE`. If the target directory already exists,
`git fafo` exits early.

When a language is provided, `git fafo` expects template repositories named
`agent-template-<language>` under the current GitHub account and scaffolds the
project with Copier. When the language is omitted, `git fafo` creates an empty
local directory, initializes Git, creates the remote repository, and pushes the
empty initial commit.

If the GitHub repository already exists, `git fafo` can adopt it only when the
remote has no commits or only an empty initial commit. The command prompts
before adopting an existing repository. Use `--yes` or `-y` to confirm adoption
non-interactively:

```shell
# Adopt an existing empty repository without prompting

git fafo demo-repo --yes
```

Existing repositories with real content still exit with a ⚔️ conflict message;
choose a new name or clear the remote first.

Some Copier templates use trusted features such as `tasks`, which can run
commands during the scaffold. Copier blocks those templates unless trust is
explicitly enabled. After reviewing the template source and confirming that its
tasks are safe to run, pass `--trust`. The option only affects template-backed
scaffolds:

```shell
# Allow a trusted Python template to run Copier tasks

git fafo demo-repo python --trust
```

## git plonk

Clean up worktrees created by `git donkey`. The command must be run inside a
Git repository. It resolves the worktree root `git donkey` uses, which is the
`../{repo}.worktrees` sibling of the main worktree, the repository-specific
directory under `~/.local/state/git-donkey/worktrees/` for a bare repository,
or the directory named by `donkey.worktreesRoot`. It only operates on linked
worktrees listed by Git under that directory. In a bare repository collection,
worktrees another tool keeps elsewhere, such as session worktrees, are never
removed or cleaned.

```shell
# Remove completed git-donkey worktrees

git plonk
```

Default mode removes worktrees when a completion tier resolves the branch and
the worktree is clean. Three branch-name shapes are recognized offline:

- `issue-123-short-title` completes on `(#123)` in trunk history;
- df12-build roadmap branches such as `roadmap-2-2-1` and
  `roadmap-2-2-1-addendum` complete on the un-namespaced dotted id `(2.2.1)`,
  which may have two to four components; and
- legacy roadmap branches such as `road-1-2-3a-4-short-title` complete on
  `(road.1.2.3a.4)`. A task id may end the name, so `road-1-2-3a-4` works too.

An issue branch also accepts the signals GitHub writes into commit messages: a
closing keyword such as `Closes #123`, with `Fixes` and `Resolves` and their
inflections, a required separator (whitespace, or a colon with optional
surrounding whitespace), and no owner or repository prefix; a classic merge
commit such as `Merge pull request #45 from owner/issue-123-short-title` in the
subject of a real merge commit, whose branch segment matches exactly, whatever
its pull-request number; and the branch name appearing verbatim in a bounded
context.

### GitHub fallback

When no offline signal resolves a branch, `git plonk` asks GitHub whether a
merged pull request exists for it. The fallback is enabled by default when the
principal remote is GitHub and `gh` is installed. The query is read-only, and a
result is accepted only when its head branch, base branch (the advertised
trunk), head owner, and head commit match the request. The commit check keeps a
reused branch name from completing new work on the strength of an earlier
merge. A failed, timed-out, malformed, or mismatched response counts as
unknown, never merged. Pass `--no-github` to disable the fallback. A missing
`gh` is reported once as a notice and also disables it.

### Upstream-gone check

The opt-in `--upstream-gone` check treats a branch whose configured upstream no
longer exists as completed. It reads `branch.<name>.remote` and
`branch.<name>.merge` and asks
`git ls-remote --exit-code --heads <remote> refs/heads/<branch>`. Only a
deleted branch completes a candidate: an upstream that still exists, was never
configured, or cannot be queried leaves it unverified. The signal is opt-in
because a deleted branch cannot distinguish a merged change from an abandoned
one. A remote configured to hide refs with `uploadpack.hideRefs` can make an
existing upstream look deleted, so the check cannot prove absence in that case.
The check reads shared repository configuration; with
`extensions.worktreeConfig` enabled it reports unknown rather than guess at a
per-worktree override. Neither `--no-github` nor `--upstream-gone` is valid with
`--soft`, which does not judge completion.

### Trunk and cleanup rules

The trunk is the default branch the principal remote advertises, discovered with
`git ls-remote --symref <remote> HEAD` and fetched explicitly, exactly as
`git donkey` selects an implicit base. A stale `<remote>/HEAD` alias is never
consulted, and there is no fallback to local `main`.

Cleanup never discards uncommitted worktree files. A completed worktree holding
modified, staged, or untracked files is skipped and reported, and the sweep
continues with the remaining worktrees, so one dirty candidate cannot strand
its clean siblings. Files ignored by `.gitignore` are the exception, because
Git's own removal rule ignores them too. A worktree whose branch or commit
changed after the sweep selected it is skipped as
`worktree changed during the sweep`. A worktree with a locked registration is
skipped as `worktree is locked`, including in a dry run, because Git refuses to
remove it. There is no option that forces removal, so a skipped worktree stays
on disk with its branch intact.

In hard mode, if Git refuses to delete a local branch, the command reports it
under a `Failed branch deletions:` heading and continues with the remaining
worktrees. Such a run exits with status 1, unlike a skip, which leaves the
status at 0.

Soft mode removes generated directories from all `git donkey` worktrees without
removing worktrees or branches:

```shell
git plonk --soft
```

The generated directory names are `target`, `node_modules`, `.venv`, `.tox`,
`.mypy_cache`, `.pytest_cache`, `.ruff_cache`, `htmlcov`, `dist`, `build`, and
`coverage`.

Hard mode removes completed worktrees and deletes their matching local branches:

```shell
git plonk --hard
```

Hard mode uses the same completion tiers and the same cleanliness preflight as
default mode. The branch is deleted only after its worktree is removed, so a
skipped worktree keeps its branch. It deletes local branches only; it never
forces a removal and never deletes remote branches.

Hard mode force-deletes each matching branch, but only while it still points at
the commit the sweep recorded and no other worktree still checks it out. A
commit made to the branch during the sweep keeps the branch and is reported as
a failed deletion, and the deleted branch's tracking configuration is removed.
A merged pull request matched by name does not prove that every local commit on
the branch was merged, and a commit made after the merge can lose its branch
reference when the branch goes. Inspect each branch tip with `git log` before
running `git plonk --hard`.

Dry-run mode prints the actions `git plonk` would take and exits without
removing generated paths, worktrees, or branches. Skips and unverified
worktrees appear in the preview too, because a preview that hid them would
misrepresent the run it previews. It can be combined with the default, soft, or
hard cleanup mode:

```shell
git plonk --dry-run
git plonk --soft --dry-run
git plonk --hard --dry-run
```

Every run ends with a summary. Each removal names the signal that justified it,
each skipped worktree names why it was left alone, and a candidate no tier
resolved is listed as unverified with one of the fixed reasons
`no completion signal found`, `GitHub completion lookup failed`,
`no upstream branch configured`, `upstream branch still exists`, or
`upstream state unknown`:

```plaintext
git-plonk: mode=hard
Removed worktrees:
- /home/user/demo.worktrees/issue-123-fix (completed by marker (#123))
- /home/user/demo.worktrees/fix-markdown-gates (completed by merged pull request #61)
Removed branches:
- issue-123-fix
- fix-markdown-gates
Failed branch deletions:
- issue-321-old (branch deletion failed)
Skipped worktrees:
- /home/user/demo.worktrees/issue-456-dirty (uncommitted changes)
Unverified worktrees:
- /home/user/demo.worktrees/adopt-whitaker (no completion signal found)
```

A run in which every candidate is skipped reports the skips rather than
claiming that no matching worktrees were found. Unverified worktrees are never
removed, and, like a skip, they leave the exit status at 0.

Hard mode also owns the end of a stack record's life. A branch that
`git donkey` created from another branch carries a
[stack record](#stack-records-at-branch-birth), and deleting it would take the
one statement about where it began with it. So before `git plonk --hard`
deletes such a branch, it writes the branch's tip to the tombstone ref
`refs/stack-tombstones/<encoded-branch>` and then clears the live record and
its anchor. The tombstone preserves the tip the parent held at deletion time,
which is what a child branch that outlived its parent needs and what the
parent's own history can no longer supply. It does not necessarily preserve the
commit where the child was cut: a parent rewritten after the child was created
stood somewhere else by the time it was deleted, so the tombstone names the
later tip and must not be relied on to recover the birth boundary.

A reused branch name does not overwrite the parent head an older child still
needs. When a new tip does not descend from the tip already preserved, the
earlier tip is retained at
`refs/stack-tombstone-generations/<encoded-branch>/<tip>` before the primary
tombstone is replaced or retired. When `git wheresat` recovers a parent head
for a local branch, it considers the live branch, its remote-tracking ref, and
the primary and retained tombstones in that order. It keeps the tips whose
history contains the child's recorded boundary. One such tip, or tips on one
ancestry line, selects the deepest tip. Divergent tips, or a comparison Git
cannot answer, report an ambiguity fault and select no head. If no tip contains
the boundary, the first candidate is kept so that the parent-history gate can
refuse it. An old child and a new child of the same reused parent name
therefore recover their own incarnations.

Two honest limits come with that. A tombstone preserves the tip, not the
branch's reflog, so it cannot restore the reflog history the deletion took: the
tip it keeps supplies a fork point only when that tip is the commit the child
forked from, and `git merge-base --fork-point` reads a reflog the tombstone
merely stands in for. And a branch deleted through Git alone, by
`git branch -D` rather than by `git plonk --hard`, takes its whole
configuration section with it, leaving an anchor ref that names a base but no
tip.

That last case belongs to the sweep. Before a completed run touches a worktree,
it clears the records of branches that no longer exist. A record that still
parses becomes a tombstone naming the tip it recorded, and an orphan whose
configuration went with the branch is cleared without inventing anything in its
place. The summary keeps the two apart, because reporting them alike would
claim a rescue that did not happen:

```plaintext
Entombed branches:
- issue-123-fix
Swept records (tip preserved):
- issue-100-parent
Swept records (no tip to preserve):
- issue-101-plain-deleted
Pruned tombstones (older than 90.days.ago):
- issue-050-stale
```

Tombstones do not accumulate. Every completed run prunes the tombstones written
before `stack.tombstoneExpire`, a Git date expression defaulting to
`90.days.ago`, which is the same horizon as Git's own `gc.reflogExpire`. A
value Git cannot parse stops the run before anything is touched, because Git
reads an unparsable date as _now_ and would prune every tombstone in the
repository. The [shared stack record](stack-records.md) design documents the
full lifecycle.

## git wheresat

`git wheresat` answers "where should this branch be rebased onto?" for a
stacked branch. It locates the exclusive replay boundary — the commit before
the branch's own work — and prints a replay plan: a backup ref for the child
tip, then `git rebase --onto <target> <old-base> <branch>` with the target and
the boundary in full, so the replay can be checked before it is run and undone
from that ref if it is wrong. Work already landed in the trunk (a squash merge,
for example) is dropped by that replay.

```shell
# Report the replay boundary of the branch checked out here

git wheresat

# Report the boundary of another branch by name

git wheresat --branch issue-123-fix
```

Without `--record` the command never moves a branch, never changes a worktree
or the index, and writes no stack record. With `--record`, the command stores
when the refresh starts and finishes. A squash that overlaps that write leaves
its ordering uncertain. The tool treats an integration as later only when it
follows the completed write. See the
[refresh interval contract](stack-records.md#refresh-observation-time). The
command also adds persistent evidence refs under `refs/wheresat/`: a fetched
parent head is cached at
`refs/wheresat/parent-head/<owner>/<repository>/<number>` so later runs need
not fetch it again, and a boundary ref is retained at
`refs/wheresat/boundary/<branch>` for a boundary that nothing else reaches, so
a later `git gc` cannot collect it.

It exits with one of four statuses:

| Status | Meaning                                                                                                |
| ------ | ------------------------------------------------------------------------------------------------------ |
| `0`    | established: a boundary was found                                                                      |
| `1`    | unresolved: the evidence refused a boundary, and the report says which check refused it                |
| `2`    | a usage, configuration, or startup error, or a failed write, with no assessment behind it              |
| `3`    | indeterminate: the repository could not answer a question the procedure asked, so no answer is claimed |

_Table 1: The four exit statuses._

A missing or unusable GitHub credential is not status `2`. A run that reaches
the forge reads the refusal as a question it could not ask, reports
`indeterminate`, and exits with status `3`, naming `GITHUB_TOKEN`, `GH_TOKEN`,
and the credential cache path in its reasons; a run asked to stay offline is
offered no forge at all. Status `2` stays for a failure with no boundary
assessment behind it at all.

`--json` prints a versioned envelope (`"schema": "git-wheresat/1"`) on every
exit status, refusals included.

Options:

- `--branch` names the branch to read; it defaults to the branch checked out
  where the command runs, and a detached HEAD needs it named.
- `--onto` names the replay target; it defaults to the principal remote's
  default branch, resolved locally from `refs/remotes/<remote>/HEAD`, and is
  required when the repository has no such alias.
- `--parent OWNER/REPO#N` names a parent pull request. The run reads it through
  the forge and fetches the parent's head, which is what the
  `parent-history-intact` check judges the candidate against. A head fetched
  this way also proposes an attested boundary candidate of its own, because a
  pull request's head is an exact observation; a head recovered instead from
  the live parent branch, a tombstone (primary or retained generation), or the
  parent's remote-tracking ref is used only as the parent head to judge
  against, and proposes nothing. When more than one local candidate exists, the
  compatible tips whose history contains the child's recorded boundary are
  kept; one such tip, or tips on one ancestry line, selects the deepest tip,
  while divergent or unanswered comparisons report ambiguity and select no head.
- `--remote` names the principal remote to read.
- `--limit` bounds the commit-to-pull-request association search: how many of
  the child's newest commits the run asks GitHub about, counted back from the
  child's tip. It defaults to `20`, and the adapter asks about at most `20`
  however large a limit it is given, so a larger value is not a longer search.
  A history longer than the window the search examined refuses the search
  rather than reporting that nothing is associated with the child, so a parent
  further back than the window has to be named with `--parent`.
- `--heuristic-window` bounds the deep scan: how many of the target's newest
  commits `--deep` reads for tree-identity and cumulative-patch-identity
  evidence. It defaults to `200`, and the report states the window it scanned —
  a scan the window cut short is reported as a warning that names the window
  rather than read as a complete one.
- `--explain` prints the gate table: every check, its outcome, and the reason
  for it.
- `--json` prints the versioned envelope described above.
- `--op-id` names this run; an id that could escape the `refs/wheresat/op/`
  namespace is refused with status 2.
- `--record` refreshes the branch's
  [stack record](#stack-records-at-branch-birth) — the boundary, the tip the
  record was written from, and the evidence kind that says a run restated it —
  instead of only reading it. A refresh never invents a record: a branch no one
  recorded is reported, not recorded. It also writes only a boundary the run
  established from attested evidence, so a run that had to derive one still
  reports the boundary and warns that nothing was recorded. If the initial
  record observation cannot be read, the refresh is refused with the read
  failure. The record and its anchor remain unchanged.
- `--expected-old` names the commit the record's anchor ref must hold for
  `--record` to replace it. It is required when the anchor ref exists — a write
  that names no expectation is refused with status 2 rather than replacing a
  record the user did not read — and must not be given when it does not,
  because re-creating a collected anchor replaces nothing. Git performs the
  same comparison again at the write, so an anchor that moves in between is
  refused rather than overwritten. When writers use the shared mutation lock, a
  change to the observed record also stops the refresh, even if the anchor
  stays put. Direct configuration edits bypass the lock. A refresh can
  overwrite such an edit after the comparison. Before retrying, inspect the
  [four stored configuration values](v0-3-0-migration-guide.md#inspect-a-stack-record),
  including the parent. The anchor ref is separate.

A refresh records the replay target and the host's UTC time. A squash already
included in that target does not weaken the record. An earlier target alone
cannot prove when the squash happened. Gate 8 can compare the forge merge time
with the refresh time if the clocks are synchronized. A later squash that
excludes the boundary demotes the record to derived evidence. Both text and
JSON reports retain the source kind and show its effective tier.

Missing timestamps and observations in the same second leave the order unknown
when inclusion cannot be established. Independent evidence may still establish
the same boundary. A pending rival with equally strong or stronger evidence
prevents establishing a different boundary. See the
[recovery design](squash-restack-boundary-recovery.md#refresh-observation-time)
for the clock assumption.

Refresh a record when its anchor ref has been collected — the configuration
still names the boundary, and the refresh writes the ref back — or when the
record should say the branch has been restated at the tip it has since reached.

```shell
# Re-anchor a record whose ref git gc collected

git wheresat --record

# Replace the record the run read, naming what its ref must hold

git wheresat --record --expected-old <commit>
```

A record goes stale when the branch's own history is rewritten under it. Once
the parent has been integrated and the branch restacked onto it, the tip the
record was written from is no longer on the branch, so the record stops being a
claim about where the branch came from: the run reads it as derived evidence,
answers with the boundary the surviving history agrees on, and `--record`
writes nothing back. Only an attested claim is written back, and the record's
own claim is the only attested source the local path has, so a refresh restates
the boundary the record already names — it re-anchors the commit and restates
the tip the branch is at, so a later reader can tell the record was restated by
a run rather than left as the claim written at birth. That restating is for a
record that is still current. A stale record is not written back: the local run
answers from the surviving history, which is nobody's declaration, and warns
that nothing was recorded — so what a reader finds under a restacked branch is
the claim written at birth, unchanged. Moving a record to a new boundary needs
an attested account of where the parent went, which local evidence cannot give.

`--no-fetch` performs no Git transport, so the parent's head is not fetched and
no cache ref is written, while queries to the forge are still permitted.
`--offline` performs no network access of any kind: it disables all Git
transports and refuses Git's lazy fetch of a missing object from a partial
clone's promisor remote, so an object the local repository lacks is reported
unavailable rather than fetched. No forge query runs and no parent is
identified: the run answers from the stack record and local ancestry, and a
parent-identification question it declined to put is reported as skipped rather
than as a question it could not answer. `--deep` derives the tree-identity and
cumulative-patch-identity candidates by comparing the child against the
target's content; those are inferred evidence, so the option can add candidates
to the report and can never change the verdict.

Evidence is weighted in tiers: attested (the stack record `git donkey` wrote at
the branch's birth, a refreshed record, a fetched parent pull request head),
derived (the merge base, the fork point), and inferred (tree identity, patch
identity). Only attested and derived evidence can establish a boundary;
inferred evidence is reported but never decides. `--explain` shows the tier of
each line of evidence and the eight named checks.

Gate 7 checks for repeated work. Restoring content already present at the
boundary after a temporary edit does not by itself count as repeating the
parent's work. Recreating landed content after returning a path to its
pre-integration state, including across several commits, still blocks replay.
Several different intermediate versions on a landed path also leave the
restoration uncertain and conservatively refused. Separate temporary edits,
each followed by restoration, remain permitted. Adding or editing unrelated
files before or between these changes does not hide a repeated landed path.

Warnings change neither the verdict nor the exit status. The run warns when the
worktree holding the branch has uncommitted changes, and when a rebase, merge,
cherry-pick, revert, or bisect is already in progress there. A worktree whose
state cannot be read is warned about too, because a run that warned about
nothing would be read as a run with nothing to warn about.

A named-target query checks the selected ref for movement around the fork-point
read. This is the explicit target ref or, when no target is given, the selected
remote's default ref. If that ref moves or its reflog changes or is absent, it
provides no fork-point corroboration. Independent evidence, such as an
attestation, still counts. When the report identifies target movement, retry
with a stable target. The checks cannot detect identical reflog contents
restored between reads.

The two honest limits documented under [`git plonk`](#git-plonk) still bound
what a tombstone can carry here. A tombstone — primary or retained generation —
preserves a deleted branch's tip but not its original reflog history; that tip
can still supply the fork point when it is the commit the child forked from,
but it need not be the birth boundary because the branch may have moved after
the child was cut. Tombstone queries skip target observation checks and use the
tombstone's own reflog checks, so target movement during such a query does not
necessarily make fork-point evidence unavailable. A branch deleted through
plain Git leaves an anchor that names a base and no tip, so a run whose only
record of the parent is that anchor has no parent head to judge and reports the
checks that read one as not applicable rather than answering them.

Before using refresh records from this release, stop older processes that write
stack records. Concurrent old and new writers are unsupported. Existing
released records remain readable. A refresh commits when its primary evidence
is published. Completion metadata is optional. Failure to confirm it preserves
success and prints a warning without changing the success status. Git may have
applied the annotation before reporting failure, so the warning does not assert
that the bound is absent. An interruption before commit may leave a malformed
marker that requires inspection and repair. An interruption after commit
preserves the successful record. Inspect the record before retrying. See the
[publication contract](stack-records.md#concurrent-refresh-publication).

A failed acknowledgement after primary publication may still have committed the
record. A confirmed commit returns success with a safe warning. An unverified
outcome requires inspecting the record before retrying. Interrupts retain the
successful primary when commit is confirmed and leave unknown outcomes
untouched. Warnings omit underlying exception diagnostics.

A failed write that also reports `Rollback incomplete` retains the primary
failure and adds guidance to inspect the stack record before retrying. The
attempted repair could not complete every step, so the record's state needs
inspection even if some original fields remain readable.

## git donkey-template

Display and create the template directory for the current repository. Template
files placed in this directory are automatically copied to new worktrees
created by `git donkey`.

```shell
# Display template directory path (creates directory if needed)

git donkey-template
```

The command must be run from within a Git repository. It creates the template
directory if it doesn't exist and displays its path. The template directory is
specific to the repository's remote URL, so different repositories (or
repositories with different remote URLs) have separate template directories. If
multiple remotes are configured and none is named `origin`, the command exits
with an error; rename a remote to `origin` or remove the extra remotes to
resolve the ambiguity.

## Agent skill

The [worktree-management skill](../skill/git-donkey-worktrees/SKILL.md) is
written for coding agents, and their operators, that create, reuse, and retire
linked worktrees with `git donkey` and `git plonk`. It is not needed for
ordinary editing in a checkout already selected for a task.

### Prerequisites

The skill requires Git plus `git-donkey` and `git-plonk` on `PATH`. It expects
`git donkey` to support remote-default bases, `--no-pull`, `--pull-ff`, and
`--pull-rebase`, and `git plonk` to support `--soft`, `--hard`, `--dry-run`,
`--no-github`, and `--upstream-gone`, whose help text describes the offline,
GitHub, and upstream completion tiers, and skipping worktrees that hold
uncommitted or untracked files rather than forcing their removal, as older
releases did. The skill tells the agent to check `git donkey --help` and
`git plonk --help` before relying on these behaviours.

### When it activates

The skill applies to creating an isolated branch checkout, locating or reusing
an existing worktree, preparing a stacked branch, retiring completed worktrees,
or explicitly cleaning generated directories. It does not apply to ordinary
editing, committing, or pull-request review.

### Installation

Copy or symlink the complete `skill/git-donkey-worktrees/` directory into the
agent's documented skill location, keeping the directory name and its bundled
`references/` subdirectory intact. The Python package does not install the
skill automatically; installation is agent-specific.

```shell
# Copy the skill into an agent's skill directory
cp -r skill/git-donkey-worktrees ~/.agents/skills/

# Or symlink it instead of copying
ln -s "$(pwd)/skill/git-donkey-worktrees" ~/.agents/skills/git-donkey-worktrees
```

### Supported workflows

The skill covers:

- creating a worktree from a remote-default base, an explicit base, or `.`,
- opting in to a pull with `--pull-ff` or `--pull-rebase`,
- reusing an existing branch, including its upstream constraints,
- verifying the resulting worktree's path, branch, and starting commit,
- applying template overlays copied into new worktrees,
- handing a stacked branch over to a child worktree, and
- reviewed cleanup that starts with the matching `--dry-run` preview and
  requires reading the bundled cleanup checklist first.

### Cleanup safeguards beyond the commands themselves

The bundled
[cleanup checklist](../skill/git-donkey-worktrees/references/cleanup.md) adds
safeguards that `git plonk` itself does not enforce:

- authorization for the entire preview batch, not just individual candidates,
- per-candidate checks of data and ownership before removal,
- running the preview and the execution from the same invoking worktree,
- verification of the resulting state after the run, and
- reporting of skipped worktrees, failed branch deletions, and exit statuses.
