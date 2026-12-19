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
do not stop processes. A detected blocker prevents cleanup. The operator must
resolve uncertainty before authorizing removal.

## Serialization and removal

Mutating operations for a sidecar serialize on an exclusive lock associated
with the sidecar root. Cleanup moves the reviewed candidate into a private
quarantine location before verifying it against the preview. The tool removes
it only when the quarantined tree still matches the reviewed identity and
content. A mismatch is retained for investigation. The directory lock
coordinates participating commands. It cannot stop unrelated applications
writing data.

Before unlinking, the adapter takes a Linux read lease on each regular file and
verifies the contents again while holding the leases. It checks each lease
immediately before unlinking and closes the descriptors on exit. A writer,
unavailable lease support or insufficient file descriptors can block cleanup. A
late failure may leave a partially removed task. Re-inventory the sidecar
before attempting further cleanup. Keep unrelated writers stopped throughout
removal. The lock and leases do not make directory operations atomic against
another process deliberately replacing paths.

The quarantine is an internal safety measure. It does not change the command
interface or turn expiry into deletion authority. Recovery authorization and
the matching confirmation token are still required.

## Promotion and migration

Use a task directory under the category that matches the data's retention
needs. Promote verified recovery material into `recovery/` before retiring an
experiment. Preserve its refs, commits, working-tree state, untracked files,
and verification method in its manifest. Migrations move one reviewed source
item at a time and must not absorb a checkout, sidecar root, or manifest as an
ordinary task payload.

Changing a task's category or metadata preserves omitted values. Recovery
material cannot be downgraded. Update its manifest when ownership, retention,
or recovery status changes.
