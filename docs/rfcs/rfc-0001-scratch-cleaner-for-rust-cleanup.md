# RFC 0001: A scratch cleaner for rust-cleanup

## Preamble

- **RFC number:** 0001
- **Status:** Proposed
- **Created:** 2026-12-26

## Summary

Ship a `rust-cleanup` plugin in this repository that removes expired cache
tasks from scratch sidecars. `rust-cleanup` supplies the schedule, the scan
roots, the pressure policy and the report. git-donkey keeps every rule about
what a scratch task is and how it may be removed.

The plugin only reports until the user names the categories it may delete. Even
then it deletes only expired tasks whose manifest calls them reproducible, and
and the recommended setting covers only the `cache` category. Everything else
still needs the reviewed `git scratch clean`.

It depends on the plugin contract that `rust-cleanup` proposes in its own RFC
0001, "Cleaner plugins".

## Problem

`git scratch` gives every task an owner and an expiry date, and removes one
task at a time after a person confirms it. Nobody does that regularly, so
expired tasks stay.

On one development machine with 65 sidecars, 59 expired `cache` tasks held
about 24 GB. All 59 were marked reproducible, as that category requires.

Running the existing command from a timer would not help, for four reasons:

| Obstacle                                                                                                  | Effect when nobody is watching                                                                      |
| --------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------- |
| Expiry does not authorize deletion, by [policy](../scratch-retention-policy.md)                           | There is no authority to act on                                                                     |
| The user's own `systemd --user` and `(sd-pam)` processes refuse inspection                                | Each needs `--reviewed-pid`, so on a systemd host every task is blocked                             |
| Git data, links, special files, and any unclassified entry in the sidecar block a task                    | Of 76 expired reproducible cache and experiment tasks measured, 15 passed, with under 0.1 GB in all |
| Removal keeps one open file for each file in the task, and each confirmation reads every file three times | The largest task had about 150,000 files, against a common limit of 1,024 open files                |

_Table 1: Why the reviewed command cannot simply be scheduled._

The third row is a count of the tasks' contents against the rules, not a run of
the command, and leaves process checks out.

These rules are right for a person reviewing something that may be unique. They
are the wrong rules for a cache that its owner has declared regenerable and has
let expire.

## Current state

- A sidecar is `<checkout>.scratch`, with the categories `active`, `recovery`,
  `evidence`, `experiments` and `cache`. A task is a directory with a
  `scratch.toml` manifest.
- `cache` tasks must be marked reproducible. Other categories may be.
- Mutating commands serialize on a lock on the sidecar directory and wait for
  it.
- Cleanup renames the task into a private directory beside it, inspects it
  again, takes a read lease on every file, and then unlinks.
- The scratch modules are independent of GitPython and the command line. The
  manifest writer needs `tomli-w`.

## Goals and non-goals

- Goals:
  - Remove expired caches with no person present, by a rule the user has agreed
    to in advance.
  - Never remove recovery, evidence or active tasks this way.
  - Make an interrupted removal finish by itself.
  - Keep git-donkey usable without `rust-cleanup`, and the reverse.
- Non-goals:
  - Changing how `git scratch clean` is confirmed, or what it accepts, apart
    from the service-manager rule in section 5.
  - Judging whether a repository's work has been published.
  - Classifying loose files or creating missing manifests.
  - Cleaning worktrees, which belong to `git plonk`.

## Proposed design

### 1. Who gives permission

Expiry alone still permits nothing. Unattended removal needs three statements,
each made by someone in advance:

1. The user names the category in the plugin's `delete` option.
2. The task's owner marks it `reproducible = true`.
3. The task has been expired for longer than the grace period.

`recovery`, `evidence` and `active` are not accepted in `delete`; naming one is
a configuration error. The retention policy gains a section that states this
rule, and its sentence that expiry does not authorize deletion stays true.

An owner who wants to keep a task has the means already: extend it with
`git scratch update … --hours`, or move it to another category. The creation
command and `git scratch audit` will say when a task could be removed
unattended.

### 2. Configuration

```toml
[plugins]
enabled = ["git-scratch"]

[plugin.git-scratch]
match = ["*.scratch"]
delete = ["cache"]
grace_hours = 48
unreadable_commands = []
```

| Option                | Default | Meaning                                                             |
| --------------------- | ------- | ------------------------------------------------------------------- |
| `delete`              | `[]`    | Categories to delete from: `cache`, `experiments`, or neither       |
| `grace_hours`         | `48`    | Time after expiry before a task may go                              |
| `unreadable_commands` | `[]`    | Commands whose refusal to be inspected the user accepts (section 5) |

_Table 2: Options. With the defaults the plugin reports and deletes nothing._

`match` is read by `rust-cleanup`, which collects the sidecars. `grace_hours`
is a whole number from 0 upwards. 0 means that a task may go as soon as it has
expired.

The recommended setting is `delete = ["cache"]`. `experiments` is accepted for
users who mark their experiments carefully, under the stricter rules below.

### 3. Finding tasks

`rust-cleanup` walks the scan roots once and passes on the directories that
`match` names, so sidecars outside those roots are not seen.

A match counts as a sidecar only if one of its category directories holds a
task with a valid manifest or an interrupted removal (section 6). Anything else
is ignored. `discover` then reads manifests only. It does not size or hash
tasks, because it runs at every sweep, which can be every few minutes.

A task becomes a candidate when section 1 allows it and its creation time is
not in the future. Other expired tasks are reported as kept, each with a fixed
reason such as `not-selected`, `not-reproducible` or `in-grace`.

An unclassified entry elsewhere in the sidecar no longer blocks a task. It says
nothing about a task that has a valid manifest. It is still reported.

### 4. What may be inside a task

Cache tasks commonly contain package caches and virtual environments, which are
full of links and clones. Removing a name is safe where following it would not
be, so the rules concern what removal would lose.

| Content                                          | `cache`          | `experiments` | `git scratch clean` today |
| ------------------------------------------------ | ---------------- | ------------- | ------------------------- |
| Symbolic link                                    | Remove the link  | Remove        | Refuse                    |
| File with other hard links                       | Remove this name | Remove        | Refuse                    |
| Socket or FIFO                                   | Remove the name  | Remove        | Refuse                    |
| Device node                                      | Keep the task    | Keep          | Refuse                    |
| A mount at or below the task                     | Keep the task    | Keep          | Refuse                    |
| Complete or bare repository                      | Remove           | Keep          | Refuse                    |
| Repository with worktrees outside the task       | Keep the task    | Keep          | Refuse                    |
| `.git` file that points outside the task         | Keep the task    | Keep          | Refuse                    |
| Empty `.git` file, as `uv` writes into its cache | Remove           | Remove        | Refuse                    |

_Table 3: Content rules._

The repository row is the one that gives something up. A clone in `cache` can
hold commits that exist nowhere else, although its owner has called it
regenerable. An experiment is where such work is more likely, so there the
repository always wins.

On the machine measured above, these rules admit 58 of the 59 expired cache
tasks, which hold 13.6 GB. The other task holds 10.9 GB and stays, because one
of its `.git` files points at a repository outside it.

### 5. Deciding that nobody is using it

The process scan stays as it is, with one change: which refusals count as an
unknown.

- A refused process in the control group `user@<uid>.service/init.scope` is the
  user's own service manager or its PAM helper, and is accepted. That file is
  readable without privileges.
- A refused process whose command name is in `unreadable_commands` is accepted.
  `sshd-session` is the example met in practice. This is the standing form of
  `--reviewed-pid`: the user states that such processes do not use scratch
  tasks.
- Any other refusal keeps the task, with the reason `process-unknown`.

A process can choose its own name and, with effort, its control group. These
rules guard against accidents, not against a hostile process of the same user,
which could delete the task itself. Two existing limits remain and will be
documented: the scan does not look at other users' processes, including
containers with mapped user IDs, nor at processes the kernel hides from their
own user.

The first rule should also apply to the reviewed command, where the same two
processes force `--reviewed-pid` on every use.

### 6. Removing a task

`remove` handles one task:

1. Open the sidecar from the directory descriptor that `rust-cleanup` supplies,
   not by its path, and take the sidecar lock without waiting. All later steps
   use descriptors. If the lock is held, keep the task as `sidecar-busy`.
2. Read the manifest again and repeat section 1. An owner may have extended the
   task a moment ago.
3. Create `.expiring-<random>` beside the task, with a record naming the task
   and its device and inode. Synchronize the record and both directories.
4. Rename the task into it. From here no process can open the task by its old
   path.
5. Walk it without following links or crossing mounts, applying section 4, and
   scan for users as in section 5.
6. If anything is wrong, rename the task back and give the reason. If a new
   task has taken its place meanwhile, leave it where it is and report it.
7. Mark the record as committed and synchronize it. From here the task is only
   ever removed, never restored. Release the sidecar lock and keep one on the
   private directory, so that a long deletion does not hold up other commands.
8. Unlink through directory descriptors, then remove the record and the
   directory.

Step 4 comes before the scan because the order carries the argument. A process
that already had the task open is found by the scan, and one that arrives later
finds nothing at the path. This replaces the leases and the three full reads.
Those protect a confirmation that a person gave for exact contents, and here
nobody confirmed any contents. The number of open files follows the depth of
the tree, not its size.

A program that still holds an unusual handle can lose its files. The data is a
regenerable cache whose expiry and chosen grace period have both passed, and
that is the loss this design accepts.

`discover` looks for `.expiring-` directories in all five categories, whether
or not any task with a manifest is left beside them. The record carries what is
needed, so a manifest that the removal has already deleted is not missed.

In a category that `delete` names, each one is a candidate, and `remove`
finishes what its record says:

| Record                     | Action                                                                   |
| -------------------------- | ------------------------------------------------------------------------ |
| Committed                  | Delete the contents and the directory                                    |
| Complete, task not moved   | Remove the record and the empty directory                                |
| Complete but not committed | Move the task back if its place is free, otherwise keep it and report it |
| Missing or damaged         | Leave it and report it                                                   |

_Table 4: Recovery after an interruption._

In any other category it is reported as `interrupted` at every sweep and left
alone. Taking a category out of `delete` withdraws the permission, also for a
removal that had begun, so the default of changing nothing holds without
exception. The report says how to finish: name the category again.

`git scratch audit` learns to name these directories, so that they do not
appear as unclassified entries and block the reviewed command.

### 7. Cargo output inside a task

`rust-cleanup` already removes stale Cargo targets inside sidecars and will
continue to. Its contract keeps any task that contains a target which that
sweep found and did not delete. A running build therefore protects the whole
task. Cargo cleanup runs first, so a task can go in the same sweep as the stale
target inside it.

### 8. Packaging

```toml
[project.entry-points."rust_cleanup.cleaners"]
git-scratch = "git_donkey.rust_cleanup_plugin:CLEANER"
```

- The module imports `rust_cleanup.plugin_api`. Only `rust-cleanup` loads it,
  so git-donkey gains no runtime dependency on it. The development group gains
  one, for type checks and the contract tests.
- The module does not import GitPython, the GitHub client or the command line.
  A test asserts that, because the import runs at every sweep.
- The user installs both into one environment:
  `uv tool install rust-cleanup --with git-donkey`. That does not replace a
  separate installation of git-donkey's commands.

The two copies of git-donkey can then have different versions. Both must agree
on the lock, the manifest format and the `.expiring-` record, so these become a
documented on-disk interface. An unknown manifest or record version means that
the task is kept.

## Requirements

### Functional requirements

- With default options, nothing is deleted or modified, including what an
  earlier configuration left unfinished.
- A task in `active`, `recovery` or `evidence` is never moved or changed.
- A task extended, reclassified or changed to not reproducible before step 4 is
  kept.
- Every kept candidate has one reason from a fixed list.

### Safety requirements

- Nothing outside the task is unlinked, changed in mode, or followed into.
- After a kill at any point, the next sweep finishes the removal, restores the
  task, or leaves it and says so. That holds when the last manifest in the
  sidecar is gone and when the category is no longer selected. It never deletes
  a task whose record is not committed.
- The rules above are invariants over many orders of events, so they are tested
  as such, as listed below.

Tests:

- A Hypothesis state machine runs the steps of section 6 against a real
  directory tree. It generates sidecar layouts, categories, choices of
  `delete`, extensions and reclassifications by another command, and a kill
  after any step, and checks every safety requirement after each action.
- The recovery table is small enough to enumerate: one parametrized case for
  each kind of record, with the category selected and not selected.
- Links, mounts, hard links, special files and processes that appear at each
  step are named examples, because each needs its own set-up on a real
  filesystem.
- Each check has a planted fault that a test catches.

### Technical requirements

- `discover` reads only directory entries and manifests.
- Open files stay bounded by the depth of the tree.
- Linux only, like the existing removal.

## Compatibility and migration

Tasks created before a user enables deletion were given an expiry date that
meant "review this". The defaults keep that meaning. The setup guide will ask
users to run a preview, extend what they want to keep, and only then set
`delete`.

Agent instructions that say an expiry date is not permission to delete stay
correct for every category that is not named in `delete`. The scratch skill in
[agent-helper-scripts](https://github.com/leynos/agent-helper-scripts) should
tell agents to put only regenerable data in `cache`.

The work can land in this order:

1. The service-manager rule for process scans, which also helps the reviewed
   command today.
2. The plugin with reporting only, once `rust-cleanup` has the contract.
3. The record, the removal and its recovery, together with the policy change
   and `audit` support.
4. A measured trial with `delete = ["cache"]` before the option is recommended
   in the guide.

An architectural decision record should capture section 1 and section 4 when
this RFC is accepted.

## Alternatives considered

### Option A: Schedule `git scratch clean` with its present rules

This needs no new removal code, but it frees almost nothing, as Table 1 shows,
and a script that feeds tokens back to the command turns the confirmation into
a formality.

### Option B: A `git scratch sweep` command with its own timer

git-donkey would then need its own scan roots, schedule, pressure policy and
reporting, all of which `rust-cleanup` has. The removal in section 6 does not
depend on the plugin, so such a command remains possible for users who do not
run `rust-cleanup`.

### Option C: Put the scratch rules in rust-cleanup

The manifest, the lock and the policy would then be defined twice and could
drift apart. The tool that writes the data should own its removal.

### Option D: Permission in each manifest

A key such as `unattended = true` would be the most explicit. Existing tasks
would never qualify, and whoever creates a task would have to remember a second
flag that means nearly the same as `reproducible`. It could be added later for
`experiments`.

| Topic                          | Proposal | A: schedule clean | B: own sweep | C: in rust-cleanup | D: manifest key |
| ------------------------------ | -------- | ----------------- | ------------ | ------------------ | --------------- |
| Frees existing expired caches  | Yes      | Almost none       | Yes          | Yes                | No              |
| Permission is explicit         | Yes      | No                | Yes          | Yes                | Most            |
| One owner of the scratch rules | Yes      | Yes               | Yes          | No                 | Yes             |
| One schedule and report        | Yes      | No                | No           | Yes                | Yes             |

_Table 5: Comparison of options._

## Open questions

- May a clone in a `cache` task be removed without checking for unpublished
  commits? The proposal says yes, because most of the measured space is in
  tasks that contain Git data. The careful answer, no, would leave about 1 GB
  removable instead of 13.6 GB.
- Is 48 hours the right default for `grace_hours`? It doubles the default life
  of a task.
- Should `experiments` be accepted at all in the first version? Leaving it out
  would make the rule simpler to explain.

## Recommendation

Accept a plugin that removes expired, reproducible `cache` tasks when the user
asks for it, by renaming first and checking afterwards. Fix the service-manager
refusal first, since the reviewed command benefits at once.
