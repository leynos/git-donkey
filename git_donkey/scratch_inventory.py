"""Enumerate sidecar directories for audits and cleanup reviews.

scratch_inspect.classify identifies loose entries and scratch_policy.Category
names the supported retention directories. Unknown or malformed entries block
removal. Filesystem failures propagate to the command boundary so they
cannot be mistaken for an empty inventory.
"""

import collections.abc as cabc
import datetime as dt
from pathlib import Path

from git_donkey.scratch_inspect import classify
from git_donkey.scratch_policy import Category, UnknownEntry
from git_donkey.scratch_review import Inventory, TaskReader, describe
from git_donkey.scratch_runtime import validated_root

type Reader = cabc.Callable[[Path, Category, str], TaskReader[Path]]


def scan(root: Path, now: dt.datetime, reader: Reader) -> Inventory:
    """Inventory the direct children of each real category directory.

    Parameters
    ----------
    root : Path
        Absolute sidecar directory.
    now : datetime.datetime
        Observation time in UTC.
    reader : Reader
        Open a read-only task handle for a root, category and name.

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
    root = validated_root(root)
    if not root.exists():
        return result
    for path in sorted(root.iterdir()):
        if path.name == "README.md" and path.is_file(follow_symlinks=False):
            continue
        if path.name in Category and path.is_dir(follow_symlinks=False):
            _category(result, path, now, reader)
        else:
            result.unclassified.append(UnknownEntry(path.name))
    return result


def _category(result: Inventory, path: Path, now: dt.datetime, reader: Reader) -> None:
    """Treat every malformed child as unclassified."""
    for child in sorted(path.iterdir()):
        try:
            task = reader(path.parent, Category(path.name), child.name)
            result.tasks.append(describe(task, now))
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
