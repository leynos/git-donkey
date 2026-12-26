# git-donkey 0.3.0 migration guide

This guide covers the user-visible changes in git-donkey 0.3.0 for users
upgrading from 0.2.0. The release adds two commands: `git scratch`, for
organized repository scratch data with task manifests and reviewed cleanup, and
`git wheresat`, which reports a stacked branch's replay boundary. `git donkey`
and `git plonk` now work in bare repositories, and `git plonk` recognizes more
completed worktrees. No existing command is removed or renamed.

**Preview `git plonk` before the first run after upgrading.** It can now remove
worktrees that 0.2.0 kept. See [`git plonk` completion](#git-plonk-completion).

## Who is affected

Everyone who runs `git plonk` should read the next section before the first run
after upgrading. Users of bare repositories can now use `git donkey` in them.

Users who keep task-local experiments, recovery data, evidence or reproducible
cache files can use the new `git scratch` command to keep those items under a
repository sidecar. Unless overridden with `--root`, the sidecar is
`${WORKTREE_PATH}.scratch` when `WORKTREE_PATH` is set. Otherwise the command
uses the current repository path with `.scratch` appended.

Each created task has a `scratch.toml` manifest recording its owner, purpose,
source repository, creation time, retention class and reproducibility. Tasks
expire after 48 hours by default, and creation prints the expiry date.
Expiration makes a task eligible for review. It does not authorize removal.

## `git plonk` completion

Version 0.2.0 removed a worktree only when a completion marker for its branch
name, such as `(#123)`, appeared in the trunk's history. Version 0.3.0 also
accepts these signals:

- a closing keyword such as `Closes #123`, a merge commit naming the branch, or
  the branch name itself, in the trunk's commit messages, for an issue branch;
- roadmap names such as `roadmap-2-2-1`, completed by `(2.2.1)`; and
- a merged GitHub pull request for the branch. This check is **on by default**
  when the first remote is on GitHub and `gh` is installed. It accepts only a
  pull request whose head commit is the branch's current commit.

Worktrees with modified, staged or untracked files are still skipped, as are
locked ones. Ignored files are still removed with their worktree.

Run `git plonk --dry-run` first: it names the signal behind each removal. Pass
`--no-github` to leave out the GitHub check. The new `--upstream-gone` option,
off by default, also treats a branch as completed when its upstream branch no
longer exists. A deleted upstream does not prove that the work was merged. See
the [cleanup guidance](users-guide.md#github-fallback).

Worktrees that no signal resolves are now listed under `Unverified worktrees:`.
Scripts that read the summary must allow for the new section and for the signal
shown beside each removal.

## Bare repositories and base revisions

`git donkey` 0.2.0 refused a bare repository, including a linked worktree
attached to one. Both now work. New worktrees of a bare repository go under
`~/.local/state/git-donkey/worktrees/`, and `git plonk` cleans up the same
place. Set `donkey.worktreesRoot` to choose another directory. Repositories
with a main worktree keep the `../{repo}.worktrees` layout. See
[bare repositories](users-guide.md#bare-repositories-and-the-worktree-root).

If the bare repository has a remote, that remote needs a fetch refspec, which a
plain `git clone --bare` does not set. Without one, `git donkey` exits with
status `2` and prints the `git config` command that adds it.

The base of a new branch can now also be a remote-qualified branch such as
`origin/main`, a tag, or any revision that names a commit.

## `git wheresat` fork-point checks

Fork-point corroboration now checks the selected target ref for movement. This
is the explicit target ref or, if omitted, the selected remote's default ref.
Changed or absent reflogs provide no corroboration. Independent evidence can
still establish a boundary. Reports that cannot answer because a target moved
now return `indeterminate` with exit status `3`. Scripts must handle this
result. See the [fork-point guidance](users-guide.md#git-wheresat).

## `git scratch`

Create a task with the intended retention category and a short purpose:

```shell
git scratch create experiments issue-42-probe \
  --purpose "Reproduce issue 42"
```

The command also supports `migrate` for moving an individual item into a
manifested task, `update` for changing task metadata or retention category,
`inventory` for classifying paths, and `audit` for reporting manifested and
unclassified sidecar contents.

Cleanup is a reviewed operation. First inspect the preview and confirmation
token:

```shell
git scratch clean experiments issue-42-probe
```

After confirming that the owner has finished, no unique work remains, and no
active process or review depends on the data, repeat the command with
`--confirm TOKEN`. Recovery data additionally requires `--authorize-recovery`.
Git repositories are retained for manual review, and process inspection is
best-effort. The tool does not stop processes. Stop all writers before running
`migrate` or `clean`, and keep them stopped until each command finishes.

An `update` that keeps the category, for example to extend the expiry, reads
and replaces `scratch.toml` only. Changing the category and `clean` inspect the
whole task, and `migrate` inspects the item before moving it into a new task.
All three refuse symlinks, mounts and special files anywhere in what they
inspect. See
[retiring a task that holds links](users-guide.md#retiring-a-task-that-holds-links)
for a task that holds a virtual environment or a uv cache.

A permission error while inspecting a same-user process blocks `migrate`,
`clean` and an `update` that changes the category. So does a process holding a
path longer than 4,095 bytes, unless device and inode decide: it blocks as a
user if it holds something scanned in the task, and is ignored if something was
scanned and none of it is on the entry's device. A scan that found nothing
decides nothing. A mount in the task is refused, and `--reviewed-pid` cannot
waive that. A task or source that itself holds such paths is refused. After
manually checking that a process reported as incompletely inspected is
unrelated, pass `--reviewed-pid PID` to each affected command invocation. It
has no effect on an `update` that keeps the category. Use it on both cleanup
preview and confirmation, and recheck each PID every time. Known process
activity cannot be waived. The check is best-effort and requires Linux procfs,
including readable `mountinfo`.

## `git wheresat --record` refreshes

For writers using the shared mutation lock, `--record --expected-old` now
refuses a refresh if the observed record changed, even when the anchor ref has
not moved. Direct configuration edits bypass the lock and can be overwritten
after the comparison. Scripts must handle this refusal.

Python callers of `StackRecordRefresher.refresh` and
`GitStackRecordWriter.refresh` must pass the complete record observed before
assessment as the keyword-only argument `expected_record`. They must also pass
`completion_clock`, a callable returning an aware UTC `datetime.datetime`.
Choose that clock once in application composition and supply it explicitly:

```python
from git_donkey.utc_clock import utc_now

writer.refresh(
    replacement,
    previous.base,
    expected_record=previous,
    completion_clock=utc_now,
)
```

The writer no longer accepts `refresh_clock` on its constructor, and refresh
never selects a host clock implicitly. Direct `WheresatWrites` construction
also requires a clock. Non-refresh writer construction remains unchanged.
Ordinary success still returns `None`; degraded successful refreshes now return
`RefreshWarning` rather than presentation text. Render it through
`stack_record_refresh_messages.warning_text()` at the caller boundary. The CLI
continues to choose its production clock at command composition and prints the
existing warnings with unchanged success statuses.

### Inspect a stack record

Before retrying, inspect all four stored configuration values, including the
parent. The anchor ref is separate. Run this shell snippet and type the branch
name on the next line without quotes or escapes. For example, enter `topic`,
`topic.stack-child` or `o'brien` literally.

```sh
if IFS= read -r branch && git check-ref-format "refs/heads/$branch"; then
    for key in stackparent stackbase stackbaserecordedfrom stackbaseevidence; do
        printf '%s\n' "$key"
        git config --local --get-all "branch.$branch.$key"
    done
fi
```

The double quotes keep the name in one argument. Apostrophes in the input are
data. Exact keys need no regular-expression escaping. Values appear in the
order shown above. A missing key has no value below its label.

## Compatibility

All commands available in 0.2.0 remain available with their existing names. The
wider `git plonk` completion checks described above are the one changed default.
`--reviewed-pid` adds an explicit process-inspection review option to
`git scratch migrate`, `git scratch clean` and a `git scratch update` that
changes the category.

## Stack-record refresh targets

`git wheresat --record` now captures the resolved refresh target and UTC time in
`branch.<branch>.stackBaseEvidence`. Older readers treat this extended value
as unclassified evidence, which may change precedence. Birth and legacy records
remain readable.

A squash already included in the refresh target does not demote the record. An
absent, ancestral, divergent or unreadable target alone cannot establish
refresh ordering. A pending rival with equal or stronger evidence blocks
establishment of a different boundary. An old `--onto` alone cannot prove
whether the squash happened before or after refresh.

See the [users' guide](users-guide.md#git-wheresat) for refresh usage and the
[stack-record design](stack-records.md) for the storage format.

### Refresh observation time

New refresh records extend the evidence value to
`stack-record-refreshed@v1:<JSON>`. Readers predating the extension may
classify it as unknown or malformed. Older records remain readable without
migration. The start is captured before lock admission. Publishing start-only
evidence successfully commits the primary record. Completion is sampled after
publication and annotated as optional metadata. Under synchronized host and
forge clocks, integration after completion demotes the record and integration
before the start preserves it. Overlapping or same-second observations remain
indeterminate. Released older records have no interval and cannot prove a later
integration. See the
[recovery design](squash-restack-boundary-recovery.md#refresh-observation-time)
for the full contract and limitations.

The new tuple binds observations to the stored parent, boundary and recorded
child tip. Stop old record-writing processes before upgrading. Concurrent old
and new writers are unsupported. Released bare evidence kinds need no
migration. Unreleased delimiter-only extended forms are rejected. A pending
marker from an interrupted pre-commit write is malformed and requires
inspection and repair. Clock or annotation failure after commit preserves
primary success and warns that completion metadata could not be confirmed. The
annotation may already have applied before Git reported failure, so the warning
does not assert that the bound is absent. Cancellation after commit propagates
without rollback. See
[publication](stack-records.md#concurrent-refresh-publication).

A reported final-write error is checked against the stored primary. Confirmed
publication returns success with a warning. Unknown publication is reported
explicitly and requires inspection before retrying. Neither case rolls back a
possibly committed record. Cancellation keeps its original exception and a safe
note about the observed publication state.

Failed writes now report incomplete rollback explicitly while retaining the
primary error. If the diagnostic says `Rollback incomplete`, inspect the stack
record before retrying. This adds operator guidance and bounded telemetry,
without changing the command's failure status or successful publication rules.

Python callers should inspect `StackRecordError.restoration_complete` and use
`stack_record_refresh_messages.error_text(error)` when presenting rollback
failures. The domain error's `str()` retains its original diagnostic. Create
and refresh command output already use this renderer and retain rollback
guidance.
