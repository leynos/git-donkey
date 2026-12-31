# Migration guide: v0.3.0 to v0.3.1

## Who should read this

Users of `git scratch` on a Linux host with systemd, and anyone whose scripts
pass `--reviewed-pid` or absolute paths to work round version 0.3.0. The
release changes nothing in `git donkey`, `git plonk` or `git wheresat`, and no
step is required.

## Impact at a glance

| Priority          | Area                   | What to do                                            |
| ----------------- | ---------------------- | ----------------------------------------------------- |
| Review if enabled | `--reviewed-pid`       | Stop passing it for the systemd user manager.         |
| Review if enabled | Units that hold a task | Stop them before cleaning, migrating or promoting it. |
| Optional          | `git scratch migrate`  | Name the source by a path with `..` where convenient. |

_Table 1: Obligations when moving from v0.3.0 to v0.3.1._

## 1. Stop reviewing the systemd user manager

Version 0.3.0 asked for `--reviewed-pid` twice for every task on a host with a
systemd user session: once for the user manager, `systemd --user`, and once for
its helper `(sd-pam)`. Version 0.3.1 asks systemd which process is the user
manager, and passes over what Linux denies about those two processes.

### Command before: user manager

```shell
git scratch clean experiments issue-42-probe \
  --reviewed-pid 1423 --reviewed-pid 1424
```

### Command after: user manager

```shell
git scratch clean experiments issue-42-probe
```

Passing the option for them still works. Remove it from scripts all the same:
the process IDs change at each login, so a stored one can come to name another
process.

`git scratch` still cannot see the files that the user manager holds for a
unit. Stop a unit that keeps the task's files in its file descriptor store,
watches or listens in the task, or writes its output to a file there, before
cleaning, migrating or promoting the task, and for a service that preserves its
descriptor store also run `systemctl --user clean --what=fdstore SERVICE`. The
[users' guide](users-guide.md#scratch-sidecars) describes both rules.

## 2. Name a migration source with parent components

Version 0.3.0 refused any source with `..` in its path as a redirected path.
Version 0.3.1 accepts it when no component of the path, before or after a `..`,
is a symbolic link and every component exists.

### Command before: source path

```shell
git scratch migrate evidence old-log "$(realpath ../loose.log)" \
  --purpose "Build log"
```

### Command after: source path

```shell
git scratch migrate evidence old-log ../loose.log --purpose "Build log"
```

## What does not need to change

- Tasks, manifests and sidecars made by 0.3.0 are read as before.
- A process that only calls itself `systemd` or `(sd-pam)` still needs a review,
  and so does each of the two when systemd cannot identify it: in most
  containers, for example.
- A process seen to use a task still blocks, whichever process it is.
- A source reached through a symbolic link is still refused.

Each manual page now shows its name, section and manual title. The minimum
versions of the `cyclopts` and `platformdirs` dependencies rise to 5.8.1 and
4.16.0. An installer that manages the environment, such as
`uv tool upgrade git-donkey`, handles this.

## Migration checklist

- [ ] Remove `--reviewed-pid` for the systemd user manager and `(sd-pam)` from
      scripts.
- [ ] Stop units that hold files of a task before retiring it, and release
      preserved descriptor stores with
      `systemctl --user clean --what=fdstore SERVICE`.

## Common errors and fixes

- **Error:** `Process inspection incomplete for PID 1423`
  - **Fix:** If the process is the systemd user manager or its helper, it could
    not be recognized. The [users' guide](users-guide.md#scratch-sidecars)
    shows how to log the reason. For any other process, check what it does with
    the task, then pass `--reviewed-pid 1423`.
- **Error:** `Refusing redirected path /work/repo/../loose.log`
  - **Fix:** On 0.3.0, upgrade. On 0.3.1, a component of the path is a symbolic
    link; name the source by its real path.
