===========
git-scratch
===========

Manage repository scratch sidecars
----------------------------------

:Manual section: 1
:Manual group: Git-donkey manual

SYNOPSIS
========

**git scratch** *COMMAND* [*OPTIONS*]

**git-scratch** *COMMAND* [*OPTIONS*]

DESCRIPTION
===========

Manage task directories in a repository scratch sidecar. The default root is
``${WORKTREE_PATH}.scratch`` when ``WORKTREE_PATH`` is set, and otherwise the
current repository path with ``.scratch`` appended. Commands that accept
``--root`` can use another root. Writes require Linux ``/proc/self/fd``.

Each task has a ``scratch.toml`` manifest recording its owner, purpose,
repository, creation time, retention class and reproducibility. Created
resources expire after 48 hours by default, and creation prints the expiry
date. Set ``--hours 0`` for immediate expiry. Expiry makes an item eligible
for review. It does not authorize deletion.

COMMANDS
========

``create CATEGORY TASK --purpose TEXT``
    Create a task directory and manifest. Categories are ``active``,
    ``recovery``, ``evidence``, ``experiments`` and ``cache``. Optional
    ``--owner`` defaults to the current login. ``--hours`` sets expiry in
    hours. ``--reproducible`` records reproducibility. ``--verification`` and
    ``--capture`` record recovery verification and provenance. ``--source-ref``,
    ``--source-commit``, ``--issue`` and ``--pr`` record related context.
    Cache tasks require ``--reproducible``. Recovery tasks require a non-empty
    ``--verification``.

``migrate CATEGORY TASK SOURCE --purpose TEXT``
    Move one file or directory into a newly manifested task on the same
    filesystem. Accepts the creation metadata options and repeatable
    ``--reviewed-pid PID`` options. The source must be a single classified
    item. Moving a checkout's ``.git`` entry by itself is refused. ``SOURCE``
    may be relative and may contain ``..``. No component, before or after a
    ``..``, may be a symbolic link, and every component must exist. The source
    is moved from the path with each ``..`` collapsed. ``--root`` collapses
    ``..`` under the same rule about links.

``inventory DIRECTORY``
    Classify the immediate contents of a directory before migration or
    cleanup. It reports linked worktrees, repositories, directories, files,
    symlinks and special files separately. It only reads, so it follows
    ``DIRECTORY`` as Linux resolves it, links included, and lists entries under
    the spelling given.

``update CATEGORY TASK [--purpose TEXT]``
    Update task metadata. Omitted metadata is preserved. ``--to CATEGORY``
    promotes or reclassifies a task, and ``--hours`` resets its expiry from
    the current time. Recovery material cannot be downgraded.

    Without a category change, including ``--to`` naming the current category,
    only ``scratch.toml`` is read and replaced. The task's contents and running
    processes are not inspected, and ``--reviewed-pid`` is accepted but has no
    effect. A change of category inspects the whole tree and refuses symlinks,
    mounts and special files anywhere inside it.

``audit``
    Report manifested and unclassified items in the sidecar, including
    ownership, expiry and review status.

``clean CATEGORY TASK``
    Preview one task and print a confirmation token. Repeat with
    ``--confirm TOKEN`` only after verifying ownership has ended, no unique
    work remains, and no active process or review depends on the data. Recovery
    material also requires ``--authorize-recovery``. Git repositories are
    retained for manual review. Symlinks, mounts and special files anywhere
    inside the task block removal. A report lists at most five paths of each
    kind and counts the rest, with full numbers in ``blockers_total`` and
    ``git_state_total``. Process inspection is best-effort. The command never
    stops processes. Repeatable ``--reviewed-pid PID`` options are accepted on
    both preview and confirmation.

    A task or migration source holding paths longer than 4,095 bytes cannot be
    inspected, and ``migrate``, ``update`` to another category and ``clean``
    refuse it. Shorten the paths first, by moving the deep part up for
    instance.

    Linux cannot report a path longer than 4,095 bytes. A process whose open
    file or working directory has such a path is judged by device and inode.
    It blocks the command if it holds something scanned in the task. It is
    ignored if something was scanned and none of it is on the entry's device.
    In every other case, including an unrelated path on the task's own
    filesystem and a scan that found nothing, its inspection is incomplete and
    ``--reviewed-pid`` is needed. This applies to ``migrate``, ``update`` to
    another category and ``clean``. The scan does not enter a mount. A mount in
    the task is refused in its own right, and ``--reviewed-pid`` cannot waive
    that refusal.

    The systemd user manager and its ``(sd-pam)`` helper need no
    ``--reviewed-pid``. ``systemctl`` says which process is the manager, and
    only the denied entries of that process and its helper are passed over;
    what can be seen still blocks. Without that answer, both are reported as
    any other process is. After the real helper has exited, a process of that
    name left in the manager's session is taken for it; putting one there takes a
    deliberate change to the account's own systemd configuration, or root.
    ``git scratch`` cannot see files that the manager holds for a unit (file
    descriptor store, path or socket unit, output redirected to a file). Stop
    such units first, and release a preserved descriptor store with
    ``systemctl --user clean --what=fdstore SERVICE``.

    Before removing anything by hand from a refused task, find every mount at
    or below it. The blocker list is not a complete list of mounts, and a bind
    mount from the same filesystem has the same device. In Bash, with ``task``
    set to the task directory::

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

    Unmount each path printed, in order (deepest first), and run the commands
    again. Go on only when they print ``no mounts remain``; silence, an error
    or anything else means do not remove. Only then, after review, remove the
    regenerable directory that holds the links (``uv cache clean --cache-dir``
    for a uv cache, ``rm -r`` for a virtual environment) and preview again.

OPTIONS
========

``--root PATH``
    Override the default sidecar root. Supported by every command except
    ``inventory``.

``--reviewed-pid PID``
    On ``migrate``, ``update`` to another category and ``clean``, record that
    a same-user process whose inspection was incomplete was manually checked
    and found unrelated. Repeat the option for each process, on each invocation
    including cleanup preview and confirmation. Recheck the process before every invocation. Known activity
    remains a blocker and cannot be waived.

``-h``, ``--help``
    Display command help and exit.

EXAMPLES
========

Create an experiment with the default 48-hour expiry::

    git scratch create experiments issue-42-probe \
      --purpose "Reproduce issue 42"

Review the contents of a sidecar before migrating individual items::

    git scratch inventory ~/Projects
    git scratch migrate evidence issue-42-capture ~/Projects/capture.log \
      --purpose "Issue 42 reproduction output"

Preview an expired task before authorizing its removal::

    git scratch clean experiments issue-42-probe

SEE ALSO
========

**git**\ (1), **git-donkey**\ (1), **git-plonk**\ (1)
