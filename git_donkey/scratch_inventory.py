"""Enumerate sidecar directories for audits and cleanup reviews.

Unknown or malformed entries block removal. Filesystem failures propagate
to the command boundary so they cannot be mistaken for an empty inventory.
"""

from pathlib import Path

from git_donkey.scratch_inspect import classify
from git_donkey.scratch_policy import Category, UnknownEntry
from git_donkey.scratch_review import Inventory, describe
from git_donkey.scratch_store import Runtime, Task, validated_root


def scan(root: Path, runtime: Runtime) -> Inventory:
    """Inventory the direct children of each real category directory.

    Parameters
    ----------
    root : Path
        Absolute sidecar directory.
    runtime : Runtime
        Observation time and task dependencies.

    Returns
    -------
    Inventory
        Snapshot of the classified and unclassified paths.

    Raises
    ------
    OSError
        If a directory or task cannot be read.
    """
    result = Inventory()
    if not validated_root(root).exists():
        return result
    for path in sorted(root.iterdir()):
        if path.name == "README.md" and path.is_file(follow_symlinks=False):
            continue
        if path.name in Category and path.is_dir(follow_symlinks=False):
            _category(result, path, runtime)
        else:
            result.unclassified.append(UnknownEntry(path.name))
    return result


def _category(result: Inventory, path: Path, runtime: Runtime) -> None:
    """Treat every malformed child as unclassified."""
    for child in sorted(path.iterdir()):
        try:
            task = Task(path.parent, Category(path.name), child.name, runtime)
            result.tasks.append(describe(task, runtime.now))
        except ValueError:
            result.unclassified.append(UnknownEntry(f"{path.name}/{child.name}"))


def list_entries(directory: Path) -> dict[str, str]:
    """Classify immediate children before a migration decision.

    Parameters
    ----------
    directory : Path
        Directory whose children should be inspected.

    Returns
    -------
    dict of str to str
        Absolute entry names in sorted order and their classifications.

    Raises
    ------
    OSError
        If the directory or a child cannot be inspected.
    """
    return {str(p): classify(p) for p in sorted(directory.absolute().iterdir())}
