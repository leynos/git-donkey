"""Cyclopts composition root for git-scratch."""

import dataclasses
import json
import os
import sys
import typing as typ
from pathlib import Path

from cyclopts import App, Parameter
from git import GitError, Repo

from git_donkey.scratch_inspect import classify, inspect_tree
from git_donkey.scratch_policy import Category
from git_donkey.scratch_review import Inventory, retire
from git_donkey.scratch_store import Metadata, Task, check_move

_app = App(name="git scratch", help="Manage scratch tasks and review retention.")
_OPTIONS = Metadata()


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
    if path.resolve() != path:
        msg = f"Refusing redirected scratch root {path}"
        raise ValueError(msg)
    return path


@_app.command(name="create")
def _create(
    category: Category,
    task: str,
    *,
    root: Path | None = None,
    options: typ.Annotated[Metadata, Parameter(name="*")] = _OPTIONS,
) -> None:
    """Create a task with --purpose and report expiry (default 48 hours)."""
    item = Task(_root(root), category, task)
    print(json.dumps(item.create(options, _checkout())))


@dataclasses.dataclass(frozen=True, slots=True)
class _Migration(Metadata):
    """Include the sidecar override with creation metadata."""

    root: Path | None = None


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
    item = Task(_root(options.root), category, task)
    source = source.absolute()
    if source.name == "scratch.toml" or source.is_relative_to(item.root):
        msg = "Use update for classified items and keep manifests separate"
        raise ValueError(msg)
    if item.root.is_relative_to(source) or _checkout().is_relative_to(source):
        msg = "Cannot move the checkout or a parent of the sidecar"
        raise ValueError(msg)
    check_move(source, inspect_tree)
    print(json.dumps(item.create(options, _checkout(), source)))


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
    item = Task(_root(options.root), category, task)
    print(json.dumps(item.update(options, options.to, inspect_tree)))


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
    inventory = Inventory()
    inventory.scan(_root(root))
    print(json.dumps(dataclasses.asdict(inventory)))


@dataclasses.dataclass(frozen=True, slots=True)
class _Review:
    """Separate preview from item-specific confirmation."""

    root: Path | None = None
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
    item = Task(_root(options.root), category, task)
    print(
        json.dumps(
            retire(
                item,
                inspect_tree,
                options.confirm,
                authorize_recovery=options.authorize_recovery,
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
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        raise SystemExit(1) from exc
