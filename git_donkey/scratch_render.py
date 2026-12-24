"""Project typed scratch results into the command's JSON vocabulary.

Translate identifiers, retention instants and error classes at the CLI
boundary. Creation reports expose selected fields from the installed
manifest, leaving arbitrary owner metadata out of the stream.
"""

from pathlib import Path

from git import GitError

from git_donkey.scratch_blockers import Blocker, BlockerKind
from git_donkey.scratch_cleanup import _ConfirmationRefusalError
from git_donkey.scratch_manifest import Manifest
from git_donkey.scratch_move import MoveRefusedError
from git_donkey.scratch_remove import WithdrawalChangedError
from git_donkey.scratch_review import (
    ConfirmationError,
    Inventory,
    Preview,
    Receipt,
    RecoveryAuthorizationError,
    Summary,
)
from git_donkey.scratch_store import Task

_MESSAGES = {
    BlockerKind.WORKTREE: "Git worktree registration at {path}",
    BlockerKind.PUBLICATION: "git: {path} needs publication and working-state review",
    BlockerKind.UNSAFE: "Unsafe entry or mount at {path}",
    BlockerKind.PROCFS: "Process inspection requires procfs",
    BlockerKind.PROCESS: "Process {ref} uses {root}",
    BlockerKind.INCOMPLETE: "Process inspection incomplete for PID {ref}",
    BlockerKind.RETENTION: "{ref}",
    BlockerKind.UNCLASSIFIED: "Unclassified paths in sidecar",
}


#: Kinds that name paths, with what the unlisted ones are called.
_PATH_KINDS = {
    BlockerKind.WORKTREE: ("Git worktree registration", "Git worktree registrations"),
    BlockerKind.PUBLICATION: (
        "Git entry needing publication and working-state review",
        "Git entries needing publication and working-state review",
    ),
    BlockerKind.UNSAFE: ("unsafe entry or mount", "unsafe entries or mounts"),
}
_PATHS_LISTED = 5


_PID_KINDS = frozenset({BlockerKind.PROCESS, BlockerKind.INCOMPLETE})


def _reference_order(item: Blocker) -> tuple[int, str]:
    """Order process identifiers as numbers and everything else as text."""
    if item.kind in _PID_KINDS:
        return (int(item.reference), "")
    return (0, item.reference)


def _explain_kind(root: Path, kind: BlockerKind, group: list[Blocker]) -> list[str]:
    """Render one kind in a fixed order, counting paths past the first five."""
    ordered = sorted(group, key=_reference_order)
    shown = ordered[:_PATHS_LISTED] if kind in _PATH_KINDS else ordered
    lines = [
        _MESSAGES[kind].format(
            root=root, ref=item.reference, path=root / item.reference
        )
        for item in shown
    ]
    if hidden := len(ordered) - len(shown):
        one, many = _PATH_KINDS[kind]
        lines.append(f"and {hidden} more {one if hidden == 1 else many}")
    return lines


def explain(root: Path, reasons: list[Blocker]) -> list[str]:
    """Render review evidence relative to the inspected location.

    Parameters
    ----------
    root : Path
        Inspected source or task directory.
    reasons : list of Blocker
        Observed dependencies and retention decisions.

    Returns
    -------
    list of str
        CLI diagnostics grouped by kind, in the order each kind was first
        observed and sorted within it. A kind that names paths lists at most
        five and then counts the rest. Process identifiers are all listed,
        because each is needed for ``--reviewed-pid``.
    """
    groups: dict[BlockerKind, list[Blocker]] = {}
    for item in reasons:
        groups.setdefault(item.kind, []).append(item)
    return [
        line
        for kind, group in groups.items()
        for line in _explain_kind(root, kind, group)
    ]


def _refusal(location: Path, error: ConfirmationError | WithdrawalChangedError) -> str:
    """Append observed causes only when a refusal includes evidence."""
    label = (
        "Task changed during withdrawal"
        if isinstance(error, WithdrawalChangedError)
        else str(error)
    )
    return ": ".join([label, *explain(location, error.blockers)])


def _report(item: Task, path: Path, data: Manifest) -> dict[str, object]:
    """Return paths and retention details without exposing arbitrary metadata."""
    return {
        "sidecar": str(item.root),
        "category": item.category.value,
        "path": str(path),
        "manifest": str(path / "scratch.toml"),
        "retention": data["retention"],
        "expires_at": data.get("expires_at"),
    }


def _summary_fields(item: Summary) -> dict[str, object]:
    """Keep public summary keys independent of private field names."""
    return {
        "category": item.category,
        "owner": item.owner,
        "expires_at": item.expires_at.isoformat() if item.expires_at else None,
        "reproducible": item.reproducible,
        "recoverable": item.recoverable,
        "reason": item.reason,
    }


def _summary(root: Path, item: Summary) -> dict[str, object]:
    """Resolve the location after the shared fields in the JSON record."""
    return {**_summary_fields(item), "path": str(root / item.identifier)}


def _preview_report(root: Path, item: Preview) -> dict[str, object]:
    """Resolve inspection evidence relative to the reviewed task."""
    location = root / item.identifier
    return {
        **_summary_fields(item),
        "size": item.size,
        "git_state": explain(location, item.git_state),
        "git_state_total": len(item.git_state),
        "blockers": explain(location, item.blockers),
        "blockers_total": len(item.blockers),
        "unclassified": [str(root / name) for name in item.unclassified],
        "token": item.token,
        "path": str(location),
    }


def _inventory_report(root: Path, inventory: Inventory) -> dict[str, object]:
    """Render the audit envelope and its ordered summaries."""
    return {
        "tasks": [_summary(root, task) for task in inventory.tasks],
        "unclassified": [str(root / name) for name in inventory.unclassified],
    }


def _cleanup_report(root: Path, result: Preview | Receipt) -> dict[str, object]:
    """Render a review or a completed removal without exposing private fields."""
    if isinstance(result, Preview):
        return _preview_report(root, result)
    return {
        "removed": str(root / result.removed),
        "bytes_removed": result.bytes_removed,
        "review": _preview_report(root, result.review),
        "retained": _inventory_report(root, result.retained),
    }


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


def _diagnostic(exc: Exception) -> dict[str, str]:
    """Explain a domain refusal using the command's option spelling."""
    match exc:
        case _ConfirmationRefusalError():
            message = _refusal(exc.location, exc.error)
        case RecoveryAuthorizationError():
            message = "Recovery removal requires --authorize-recovery"
        case WithdrawalChangedError():
            message = _refusal(exc.isolated, exc)
        case MoveRefusedError():
            message = ", ".join(explain(exc.source, exc.reasons))
        case _:
            message = str(exc)
    return {"error": message, "error_kind": _error_kind(exc)}
