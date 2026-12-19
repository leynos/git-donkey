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
import functools
import getpass
import json
import logging
import os
import sys
import typing as typ
from pathlib import Path

from cyclopts import App, Parameter
from git import GitError, Repo

from git_donkey import observability
from git_donkey.scratch_inspect import Inspection, classify, inspect_tree
from git_donkey.scratch_inventory import scan
from git_donkey.scratch_manifest import Manifest
from git_donkey.scratch_policy import Category, Metadata
from git_donkey.scratch_remove import withdraw
from git_donkey.scratch_review import RecoveryAuthorizationError, Review
from git_donkey.scratch_store import Runtime, Task, confirmation, locked, validated_root

_LOGGER = logging.getLogger(__name__)


def _event(category: Category, result: str) -> None:
    """Report the decision without exposing identifiers or credentials."""
    _LOGGER.info(
        "Scratch review",
        extra={
            "operation": "scratch_review",
            "category": category.value,
            "result": result,
        },
    )


_app = App(name="git scratch", help="Manage scratch tasks and review retention.")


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


def _withdraw_event(result: str) -> None:
    """Report a bounded removal outcome without logging filenames."""
    _LOGGER.info(
        "Scratch withdrawal", extra={"operation": "scratch_withdraw", "result": result}
    )


def _withdraw(
    path: Path, reviewed: Inspection, inspect: cabc.Callable[[Path], Inspection]
) -> None:
    """Time the filesystem command at the composition boundary."""
    with observability.get_recorder().span("scratch_withdraw"):
        withdraw(path, reviewed, inspect, _withdraw_event)


def _process_context() -> tuple[Path, int]:
    """Select the local process table and current account for this command."""
    return Path("/proc"), os.getuid()


def _inspect(
    path: Path, *, procfs: Path, uid: int, reviewed_pids: tuple[int, ...]
) -> Inspection:
    """Record inspection duration independently of the read adapter."""
    with observability.get_recorder().span("scratch_inspect"):
        return inspect_tree(path, procfs=procfs, uid=uid, reviewed_pids=reviewed_pids)


def _report(item: Task, data: Manifest) -> dict[str, object]:
    """Return paths and retention details without exposing arbitrary metadata."""
    return {
        "sidecar": str(item.root),
        "category": item.category.value,
        "path": str(item.resolve_path()),
        "manifest": str(item.resolve_path() / "scratch.toml"),
        "retention": data["retention"],
        "expires_at": data.get("expires_at"),
    }


def _project(root: Path, fields: list[tuple[str, object]]) -> dict[str, object]:
    """Render category-qualified identifiers as absolute paths in JSON."""
    result = dict(fields)
    expiry = result.get("expires_at")
    if isinstance(expiry, dt.datetime):
        result["expires_at"] = expiry.isoformat()
    if "identifier" in result:
        result["path"] = str(root / str(result.pop("identifier")))
    if "removed" in result:
        result["removed"] = str(root / str(result["removed"]))
    return result


def _checkout() -> Path:
    """Discover the current linked checkout independently of its common dir."""
    if worktree := os.getenv("WORKTREE_PATH"):
        return Path(worktree).resolve(strict=True)
    with Repo(search_parent_directories=True) as repo:
        if repo.working_tree_dir is None:
            msg = "Select a checkout with WORKTREE_PATH"
            raise ValueError(msg)
        return Path(repo.working_tree_dir).resolve()


def _root(root: Path | None) -> Path:
    """Default to a sibling of the checkout and never traverse a linked root."""
    path = root.absolute() if root else Path(f"{_checkout()}.scratch")
    return validated_root(path)


def _runtime(reviewed_pids: tuple[int, ...] = ()) -> Runtime:
    """Capture one observation time and user for each command."""
    procfs, uid = _process_context()
    return Runtime(
        dt.datetime.now(dt.UTC),
        getpass.getuser(),
        functools.partial(
            _inspect, procfs=procfs, uid=uid, reviewed_pids=reviewed_pids
        ),
    )


@_app.command(name="create")
def _create(
    category: Category,
    task: str,
    *,
    root: Path | None = None,
    options: typ.Annotated[_Options, Parameter(name="*")] = _OPTIONS,
) -> None:
    """Create a task with --purpose and report expiry (default 48 hours)."""
    item = Task(_root(root), category, task, _runtime())
    print(json.dumps(_report(item, item.create(options.edits(), _checkout()))))


@dataclasses.dataclass(frozen=True, slots=True)
class _Migration(_Options):
    """Include the sidecar override with creation metadata."""

    root: Path | None = None
    reviewed_pid: tuple[int, ...] = ()


_MIGRATION_DEFAULT = _Migration()


@_app.command(name="migrate")
def _migrate(
    category: Category,
    task: str,
    source: Path,
    *,
    options: typ.Annotated[_Migration, Parameter(name="*")] = _MIGRATION_DEFAULT,
) -> None:
    """Move one inactive file or directory into a new task."""
    item = Task(_root(options.root), category, task, _runtime(options.reviewed_pid))
    manifest = item.create(options.edits(), _checkout(), source.absolute())
    print(json.dumps(_report(item, manifest)))


@dataclasses.dataclass(frozen=True, slots=True)
class _Update(_Migration):
    """Allow an explicit destination for promotion."""

    to: Category | None = None


_UPDATE_DEFAULT = _Update()


@_app.command(name="update")
def _update(
    category: Category,
    task: str,
    *,
    options: typ.Annotated[_Update, Parameter(name="*")] = _UPDATE_DEFAULT,
) -> None:
    """Edit a task or promote it with --to CATEGORY."""
    item = Task(_root(options.root), category, task, _runtime(options.reviewed_pid))
    manifest = item.update(options.edits(), options.to)
    target = dataclasses.replace(item, category=options.to or category)
    print(json.dumps(_report(target, manifest)))


@_app.command(name="inventory")
def _inventory(directory: Path) -> None:
    """Classify the immediate children of a directory before migration."""
    print(
        json.dumps({
            str(p): classify(p) for p in sorted(directory.absolute().iterdir())
        })
    )


@_app.command(name="audit")
def _audit(*, root: Path | None = None) -> None:
    """Inventory task retention and report all unclassified items."""
    sidecar = _root(root)
    inventory = scan(sidecar, _runtime())
    print(
        json.dumps(
            dataclasses.asdict(
                inventory, dict_factory=functools.partial(_project, sidecar)
            )
        )
    )


@dataclasses.dataclass(frozen=True, slots=True)
class _Review:
    """Separate preview from item-specific confirmation."""

    root: Path | None = None
    reviewed_pid: tuple[int, ...] = ()
    confirm: str | None = None
    authorize_recovery: bool = False


_REVIEW_DEFAULT = _Review()


@_app.command(name="clean")
def _clean(
    category: Category,
    task: str,
    *,
    options: typ.Annotated[_Review, Parameter(name="*")] = _REVIEW_DEFAULT,
) -> None:
    """Preview removal, or attest inactivity and release using --confirm TOKEN."""
    item = Task(_root(options.root), category, task, _runtime(options.reviewed_pid))
    service = Review(
        functools.partial(scan, runtime=item.runtime),
        item.runtime.now,
        item.runtime.inspect,
        locked,
        _withdraw,
        _event,
        confirmation,
    )
    if options.confirm is None:
        result = service.preview(item)
    else:
        result = service.remove(
            item, options.confirm, authorize_recovery=options.authorize_recovery
        )
    print(
        json.dumps(
            dataclasses.asdict(
                result, dict_factory=functools.partial(_project, item.root)
            )
        )
    )


def main(tokens: list[str] | None = None) -> None:
    """Run the scratch command and emit one JSON report.

    Parameters
    ----------
    tokens : list of str, optional
        Arguments after the executable, defaulting to the process arguments.

    Raises
    ------
    SystemExit
        If parsing fails or the operation cannot complete safely.
    """
    try:
        _app(tokens, result_action="return_value")
    except (OSError, ValueError, GitError, OverflowError) as exc:
        kind = _error_kind(exc)
        message = (
            "Recovery removal requires --authorize-recovery"
            if isinstance(exc, RecoveryAuthorizationError)
            else str(exc)
        )
        print(json.dumps({"error": message, "error_kind": kind}), file=sys.stderr)
        raise SystemExit(1) from exc


def _error_kind(exc: Exception) -> str:
    """Keep stderr categories bounded across Git and filesystem providers."""
    match exc:
        case OSError():
            return "io"
        case GitError():
            return "git"
        case OverflowError():
            return "overflow"
        case _:
            return "refusal"
