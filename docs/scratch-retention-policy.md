# Scratch retention policy

## Purpose

`git scratch` organizes task-local files in a visible sibling sidecar. Scratch
placement does not make data disposable. Every task has an owner, purpose,
source repository, creation time, retention class and reproducibility value in
`scratch.toml`.

## Categories and expiry

The supported categories are `active`, `recovery`, `evidence`, `experiments` and
`cache`. They map to the retention classes in the manifest contract. Recovery
data records provenance and how its contents were verified. Cache data must be
reproducible. Other categories may record provenance when it is needed to
understand how the data was produced.

New tasks expire after 48 hours by default. The creation command prints the
expiry timestamp. An expiry makes a task eligible for review. It does not
remove the task, establish that it is inactive, or authorize deletion.

## Review before removal

An audit inventories manifested and unclassified paths. Unknown ownership or
unclassified loose data requires investigation before cleanup. A cleanup
preview identifies the exact task, its size and fingerprint, Git state, expiry,
ownership, blockers and confirmation token. The operator confirms the same
candidate by passing that token to the cleanup command.

Before confirmation, verify that ownership has ended, no process or watcher
uses the task, no active review or incident depends on it, and unique or
unpublished work has been promoted to recovery storage or otherwise retained.
Repositories and linked worktrees are retained for manual review. Recovery
material requires explicit recovery authorization. A clean working tree does
not establish that a repository's work is published.

Process and filesystem checks are best-effort. They identify known blockers and
do not stop processes. Linux procfs, including readable mount information, is
required. A detected blocker prevents cleanup. The operator must stop writers
before migration or cleanup and resolve uncertainty before authorizing removal.
Migration captures only a best-effort snapshot. Ongoing writes can make its
copy inconsistent.

A path longer than 4,095 bytes, held open or used as a working directory,
cannot be read from procfs. The process blocks if device and inode match
something scanned in the task. It is ignored if something was scanned and none
of it is on the entry's device. Otherwise, including when the scan found
nothing, it is an inspection gap, treated like a permission error. The scan
does not enter a mount; a mount in the task is refused in its own right, and no
review of a PID waives that refusal.

A permission error while inspecting a same-user process blocks `migrate`,
`update --to` another category and `clean`. After manually checking that an
inaccessible process is unrelated, pass `--reviewed-pid PID` to record that
review. Repeat the option for each PID and for every invocation. Cleanup
requires it on both preview and confirmation. Recheck each PID before every
use. The option only accounts for an inspection gap. Known activity cannot be
waived, and inspection remains best-effort.

The systemd user manager and its `(sd-pam)` helper are the exception: their
denied entries are not an inspection gap once systemd has identified the
manager. A path too long to read in either is still reported, and anything
either can be seen to use still blocks. Files the manager holds for a unit are
not visible to these checks, so stop such units before removing or moving a
task, and release a preserved descriptor store with
`systemctl --user clean --what=fdstore SERVICE`.

## Serialization and removal

Mutating operations for a sidecar serialize on an exclusive lock associated
with the sidecar root. Creation and promotion open category and task
directories relative to that descriptor without following links. Manifest
writes use `/proc/self/fd` to stay bound to the open task directory, including
if the category is renamed during the operation. Cleanup moves the reviewed
candidate into a private quarantine location before verifying it against the
preview. The tool removes it only when the quarantined tree still matches the
reviewed identity and content. That comparison leaves out the task directory's
own change time and size, which the move itself can alter. A mismatch is
retained for investigation. The directory lock coordinates participating
commands. It cannot stop unrelated applications writing data.

Before leasing, the adapter temporarily clears write-permission bits from
ordinary files. This is intended to exclude ordinary unprivileged writers even
after a lease break. Multiply-linked files and files with set-user-ID or
set-group-ID bits are refused. The adapter then takes a Linux read lease on
each ordinary file, rechecks its contents, and checks each lease before
unlinking. A writer, unavailable lease support or insufficient file descriptors
can block cleanup. A late failure may leave a partially removed task. On normal
exceptions, write permissions are restored on retained files. Abrupt process
termination can leave retained files read-only. Re-inventory the sidecar before
attempting further cleanup.

This protection assumes ordinary unprivileged writers that cannot deliberately
change permissions or replace paths. The root lock coordinates git-scratch
writers. It does not control unrelated applications. Stop writers throughout
migration and cleanup, and do not treat the best-effort process scan as proof
that no writer exists.

The quarantine is an internal safety measure. It does not change the command
interface or turn expiry into deletion authority. Recovery authorization and
the matching confirmation token are still required. Structured INFO
observations use bounded operation and result labels and omit paths, tokens and
file content. The default recorder is `NullRecorder`; `LoggingRecorder` can
record durations for `scratch_inspect` and `scratch_withdraw`.

## Promotion and migration

Use a task directory under the category that matches the data's retention
needs. Promote verified recovery material into `recovery/` before retiring an
experiment. Preserve its refs, commits, working-tree state, untracked files,
and verification method in its manifest. Migrations move one reviewed source
item at a time and must not absorb a checkout, sidecar root, or manifest as an
ordinary task payload.

An update that keeps the category moves and deletes nothing, so it reads and
replaces the manifest under the sidecar lock without inspecting the task's
contents or processes. The manifest is always read from a file opened beneath
the task directory without following links or waiting on a FIFO, so an entry
swapped in by a writer outside the lock is refused. Every operation that moves
or removes contents inspects them and refuses symlinks, mounts and special
files.

Changing a task's category or metadata preserves omitted values. Recovery
material cannot be downgraded. Update its manifest when ownership, retention,
or recovery status changes.
