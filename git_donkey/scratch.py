"""Expose the scratch workflow as six Cyclopts commands.

``main`` wires checkout discovery, the clock and the login to the scratch
store. Create, migrate and update write manifests under policy constraints.
Inventory classifies loose files. Audit and clean use inspection and review
to report retention or withdraw a confirmed task. Each command prints JSON
on standard output and reports operational errors on standard error.
"""

import collections.abc as cabc
import dataclasses
import datetime as dt
import fcntl
import functools
import getpass
import json
import os
import sys
import typing as typ
from pathlib import Path

from cyclopts import App, Parameter
from git import GitError, Repo

from git_donkey import observability
from git_donkey.scratch_inspect import Inspection, inspect_source
from git_donkey.scratch_inventory import Reader, list_entries
from git_donkey.scratch_inventory import scan as _scan
from git_donkey.scratch_observability import (
    _event,
    _ObservedRemoval,
    _transaction,
    _withdraw_event,
)
from git_donkey.scratch_policy import Category, Metadata
from git_donkey.scratch_remove import Withdrawal
from git_donkey.scratch_render import (
    _cleanup_report,
    _ConfirmationRefusalError,
    _diagnostic,
    _inventory_report,
    _report,
)
from git_donkey.scratch_review import (
    ConfirmationError,
    Inventory,
    Preview,
    Receipt,
    Review,
)
from git_donkey.scratch_runtime import Runtime, locked, validated_root
from git_donkey.scratch_store import Task
from git_donkey.scratch_token import confirmation as _confirmation
from git_donkey.scratch_transactions import create, update

type _Scan = cabc.Callable[[Path, dt.datetime, Reader], Inventory]
type _Withdraw = cabc.Callable[
    [Path, Inspection, cabc.Callable[[Path], Inspection]], None
]
type _Event = cabc.Callable[[Category, str], None]
type _Confirmation = cabc.Callable[[Path, str], str]
type _Locator = cabc.Callable[[], Path]


@dataclasses.dataclass(frozen=True, slots=True)
class _Options:
    """Map only supported metadata fields from the command line."""

    purpose: str | None = None
    owner: str | None = None
    hours: int | None = None
    reproducible: bool | None = None
    verification: str | None = None
    capture: str | None = None
    source_ref: str | None = None
    source_commit: str | None = None
    issue: int | None = None
    pr: int | None = None

    def edits(self) -> Metadata:
        """Exclude storage and review options from domain updates."""
        return Metadata(**{
            f.name: getattr(self, f.name) for f in dataclasses.fields(Metadata)
        })


_OPTIONS = _Options()


type _Inventory = cabc.Callable[[Path], dict[str, str]]


@dataclasses.dataclass(frozen=True, slots=True)
class Inputs:
    """Supply one observation context for a scratch invocation.

    Attributes
    ----------
    now : datetime.datetime
        UTC observation time used for retention and expiry.
    procfs : Path
        Process filesystem used by the inspection adapter.
    owner : str
        Default owner recorded for newly created tasks.
    uid : int
        Account whose processes are checked.
    """

    now: dt.datetime
    procfs: Path
    owner: str
    uid: int


def _checkout() -> Path:
    """Discover the current linked checkout independently of its common dir."""
    if worktree := os.getenv("WORKTREE_PATH"):
        return Path(worktree).resolve(strict=True)
    with Repo(search_parent_directories=True) as repo:
        if repo.working_tree_dir is None:
            msg = "Select a checkout with WORKTREE_PATH"
            raise ValueError(msg)
        return Path(repo.working_tree_dir).resolve()


def _root(root: Path | None, locate: _Locator) -> Path:
    """Default to a sibling of the checkout and never traverse a linked root."""
    path = root if root is not None else Path(f"{locate()}.scratch")
    return validated_root(path)


def _withdraw(
    path: Path,
    reviewed: Inspection,
    inspect: cabc.Callable[[Path], Inspection],
    *,
    recorder: observability.Recorder,
) -> None:
    """Time the filesystem command at the composition boundary."""
    with recorder.span("scratch_withdraw"):
        Withdrawal(_withdraw_event).withdraw(path, reviewed, inspect)


def _inspect(
    path: Path,
    *,
    inputs: Inputs,
    reviewed_pids: tuple[int, ...],
    recorder: observability.Recorder,
) -> Inspection:
    """Time the read adapter using the command's process scope."""
    with recorder.span("scratch_inspect"):
        return inspect_source(
            path, procfs=inputs.procfs, uid=inputs.uid, reviewed_pids=reviewed_pids
        )


def _acquire(
    fd: int,
    *,
    recorder: observability.Recorder,
    flock: cabc.Callable[[int, int], None] = fcntl.flock,
) -> None:
    """Measure only the wait for exclusive access."""
    with _transaction(recorder, "scratch_lock_wait"):
        flock(fd, fcntl.LOCK_EX)


def _runtime(
    inputs: Inputs,
    recorder: observability.Recorder,
    reviewed_pids: tuple[int, ...] = (),
) -> Runtime:
    """Capture one observation time and user for each command."""
    return Runtime(
        inputs.now,
        inputs.owner,
        functools.partial(
            _inspect, inputs=inputs, reviewed_pids=reviewed_pids, recorder=recorder
        ),
        lock=functools.partial(
            locked, acquire=functools.partial(_acquire, recorder=recorder)
        ),
    )


@dataclasses.dataclass(frozen=True, slots=True)
class _Migration(_Options):
    """Include the sidecar override with creation metadata."""

    root: Path | None = None
    reviewed_pid: tuple[int, ...] = ()


_MIGRATION_DEFAULT = _Migration()


@dataclasses.dataclass(frozen=True, slots=True)
class _Update(_Migration):
    """Allow an explicit destination for promotion."""

    to: Category | None = None


_UPDATE_DEFAULT = _Update()


@dataclasses.dataclass(frozen=True, slots=True)
class _Review:
    """Separate preview from item-specific confirmation."""

    root: Path | None = None
    reviewed_pid: tuple[int, ...] = ()
    confirm: str | None = None
    authorize_recovery: bool = False


_REVIEW_DEFAULT = _Review()


@dataclasses.dataclass(frozen=True, slots=True)
class _Ports:
    """Compose the inventory and review services for one command."""

    recorder: observability.Recorder
    inventory: _Inventory = list_entries
    scan: _Scan = _scan
    withdraw: _Withdraw | None = None
    event: _Event = _event
    confirmation: _Confirmation = _confirmation


def _bind_scan(ports: _Ports, runtime: Runtime) -> cabc.Callable[[Path], Inventory]:
    """Bind the time and task reader shared by audit and review."""
    return lambda path: ports.scan(
        path, runtime.now, functools.partial(Task, runtime=runtime)
    )


def _service(ports: _Ports, runtime: Runtime) -> Review[Path, Inspection]:
    """Combine the review ports with one observation context."""
    return Review(
        _bind_scan(ports, runtime),
        runtime.now,
        runtime.inspect,
        runtime.lock,
        ports.withdraw
        if ports.withdraw is not None
        else functools.partial(_withdraw, recorder=ports.recorder),
        ports.confirmation,
    )


@dataclasses.dataclass(frozen=True, slots=True)
class _Commands:
    """Bind the checkout locator outside the Cyclopts argument surface."""

    locate: _Locator
    inputs: cabc.Callable[[], Inputs]
    ports: _Ports

    def _task(
        self, category: Category, task: str, options: _Migration | _Review
    ) -> Task:
        """Bind the same reviewed process scope to each task operation."""
        return Task(
            _root(options.root, self.locate),
            category,
            task,
            _runtime(self.inputs(), self.ports.recorder, options.reviewed_pid),
        )

    def _inventory(self, directory: Path) -> None:
        """Classify the immediate children of a directory before migration."""
        print(json.dumps(self.ports.inventory(directory)))

    def _create(
        self,
        category: Category,
        task: str,
        *,
        root: Path | None = None,
        options: typ.Annotated[_Options, Parameter(name="*")] = _OPTIONS,
    ) -> None:
        """Create a task with --purpose and report expiry (default 48 hours)."""
        item = Task(
            _root(root, self.locate),
            category,
            task,
            _runtime(self.inputs(), self.ports.recorder),
        )
        with _transaction(self.ports.recorder, "scratch_create"):
            manifest = create(item, options.edits(), self.locate())
        print(json.dumps(_report(item, item.verify_path(), manifest)))

    def _migrate(
        self,
        category: Category,
        task: str,
        source: Path,
        *,
        options: typ.Annotated[_Migration, Parameter(name="*")] = _MIGRATION_DEFAULT,
    ) -> None:
        """Move one inactive file or directory into a new task."""
        item = self._task(category, task, options)
        with _transaction(self.ports.recorder, "scratch_migrate"):
            manifest = create(item, options.edits(), self.locate(), source.absolute())
        print(json.dumps(_report(item, item.verify_path(), manifest)))

    def _update(
        self,
        category: Category,
        task: str,
        *,
        options: typ.Annotated[_Update, Parameter(name="*")] = _UPDATE_DEFAULT,
    ) -> None:
        """Edit a task or promote it with --to CATEGORY."""
        item = self._task(category, task, options)
        with _transaction(self.ports.recorder, "scratch_update"):
            manifest = update(item, options.edits(), options.to)
        target = dataclasses.replace(item, category=options.to or category)
        print(json.dumps(_report(target, target.verify_path(), manifest)))

    def _audit(self, *, root: Path | None = None) -> None:
        """Inventory task retention and report all unclassified items."""
        sidecar = _root(root, self.locate)
        runtime = _runtime(self.inputs(), self.ports.recorder)
        inventory = _bind_scan(self.ports, runtime)(sidecar)
        print(json.dumps(_inventory_report(sidecar, inventory)))

    def _clean(
        self,
        category: Category,
        task: str,
        *,
        options: typ.Annotated[_Review, Parameter(name="*")] = _REVIEW_DEFAULT,
    ) -> None:
        """Preview removal, or attest inactivity and release using --confirm TOKEN."""
        item = self._task(category, task, options)
        service = _service(self.ports, item.runtime)
        result = _review_task(service, item, options, self.ports.event)
        print(json.dumps(_cleanup_report(item.root, result)))


def _review_task(
    service: Review[Path, Inspection], item: Task, options: _Review, event: _Event
) -> Preview | Receipt:
    """Keep the preview query separate from confirmed withdrawal."""
    if options.confirm is None:
        return service.preview(item)
    location = item.verify_path()
    try:
        observed = _ObservedRemoval(service, event)
        return observed.remove(
            item, options.confirm, authorize_recovery=options.authorize_recovery
        )
    except ConfirmationError as exc:
        raise _ConfirmationRefusalError(location, exc) from exc


def _commands(commands: _Commands) -> App:
    """Share one lazy checkout lookup within this invocation only."""
    app = App(name="git scratch", help="Manage scratch tasks and review retention.")
    app.command(commands._create, name="create")
    app.command(commands._migrate, name="migrate")
    app.command(commands._update, name="update")
    app.command(commands._inventory, name="inventory")
    app.command(commands._audit, name="audit")
    app.command(commands._clean, name="clean")
    return app


class _Overrides(typ.TypedDict, total=False):
    """Allow individual review ports to be replaced at the entry point."""

    inventory: _Inventory
    scan: _Scan
    withdraw: _Withdraw
    event: _Event
    confirmation: _Confirmation


def main(
    tokens: list[str] | None = None,
    *,
    locate: _Locator | None = None,
    inputs: Inputs | None = None,
    **ports: typ.Unpack[_Overrides],
) -> None:
    """Run the scratch command and emit one JSON report.

    Parameters
    ----------
    tokens : list of str, optional
        Arguments after the executable, defaulting to the process arguments.
    locate : callable, optional
        Supply the checkout path instead of consulting WORKTREE_PATH or Git.
    inputs : Inputs, optional
        Fixed time, process table and identity. Defaults to the local context.
    **ports : callable
        Override inventory for directory classification or supply any of the
        scan, withdraw, event or confirmation callbacks for audit and clean.
        The CLI binds inspection and locking together for every writer so
        that a custom reporting callback cannot change the safety checks.
        Supply a Runtime directly to exercise other storage adapters.

    Raises
    ------
    SystemExit
        If parsing fails or the operation cannot complete safely.
    """

    def context() -> Inputs:
        """Avoid requiring a login or clock for help and flat inventory."""
        if inputs is not None:
            return inputs
        return Inputs(
            dt.datetime.now(dt.UTC), Path("/proc"), getpass.getuser(), os.getuid()
        )

    try:
        locator = functools.cache(_checkout if locate is None else locate)
        app = _commands(
            _Commands(locator, context, _Ports(observability.get_recorder(), **ports))
        )
        app(tokens, result_action="return_value")
    except (OSError, ValueError, GitError, OverflowError) as exc:
        print(json.dumps(_diagnostic(exc)), file=sys.stderr)
        raise SystemExit(1) from exc
