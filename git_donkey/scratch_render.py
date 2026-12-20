"""Project typed scratch results into the command's JSON vocabulary.

Translate identifiers, retention instants and error classes at the CLI
boundary. Creation reports expose selected fields from the installed
manifest, leaving arbitrary owner metadata out of the stream.
"""

import datetime as dt
from pathlib import Path

from git import GitError

from git_donkey.scratch_blockers import Blocker, BlockerKind
from git_donkey.scratch_manifest import Manifest
from git_donkey.scratch_remove import WithdrawalChangedError
from git_donkey.scratch_review import (
    ConfirmationError,
    Inventory,
    Preview,
    Receipt,
    RecoveryAuthorizationError,
    Summary,
)
from git_donkey.scratch_store import MoveRefusedError, Task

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
        CLI diagnostics in observation order.
    """
    return [
        _MESSAGES[item.kind].format(
            root=root, ref=item.reference, path=root / item.reference
        )
        for item in reasons
    ]


class _ConfirmationRefusalError(ValueError):
    """Attach the pre-review location without further storage access."""

    def __init__(self, location: Path, error: ConfirmationError) -> None:
        """Keep the original refusal and the location used for review."""
        super().__init__(error)
        self.location = location
        self.error = error


def _review_events(
    error: ConfirmationError | RecoveryAuthorizationError,
) -> tuple[str, str]:
    """Translate a typed refusal into bounded review labels."""
    if isinstance(error, RecoveryAuthorizationError):
        return "eligible", "recovery_refused"
    return ("blocked" if error.blockers else "eligible"), "token_mismatch"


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


def _summary(root: Path, item: Summary) -> dict[str, object]:
    """Keep public summary keys independent of private field names."""
    fields: dict[str, object] = {
        "identifier": item.identifier,
        "category": item.category,
        "owner": item.owner,
        "expires_at": item.expires_at,
        "reproducible": item.reproducible,
        "recoverable": item.recoverable,
        "reason": item.reason,
    }
    if isinstance(item, Preview):
        fields.update(
            size=item.size,
            git_state=item.git_state,
            blockers=item.blockers,
            unclassified=item.unclassified,
            token=item.token,
        )
    return _project(root, fields)


def _inventory_report(root: Path, inventory: Inventory) -> dict[str, object]:
    """Render the audit envelope and its ordered summaries."""
    return _project(
        root,
        {
            "tasks": [_summary(root, task) for task in inventory.tasks],
            "unclassified": inventory.unclassified,
        },
    )


def _cleanup_report(root: Path, result: Preview | Receipt) -> dict[str, object]:
    """Render a review or a completed removal without exposing private fields."""
    if isinstance(result, Preview):
        return _summary(root, result)
    return _project(
        root,
        {
            "removed": result.removed,
            "bytes_removed": result.bytes_removed,
            "review": _summary(root, result.review),
            "retained": _inventory_report(root, result.retained),
        },
    )


def _project(root: Path, fields: dict[str, object]) -> dict[str, object]:
    """Render category-qualified identifiers as absolute paths in JSON."""
    result = dict(fields)
    expiry = result.get("expires_at")
    if isinstance(expiry, dt.datetime):
        result["expires_at"] = expiry.isoformat()
    unknown = result.get("unclassified")
    if isinstance(unknown, list):
        result["unclassified"] = [str(root / name) for name in unknown]
    if "identifier" in result:
        location = root / str(result.pop("identifier"))
        result["path"] = str(location)
        _render_evidence(location, result)
    if "removed" in result:
        result["removed"] = str(root / str(result["removed"]))
    return result


def _render_evidence(location: Path, fields: dict[str, object]) -> None:
    """Expand relative references only while rendering a task preview."""
    for key in ("blockers", "git_state"):
        reasons = fields.get(key)
        if isinstance(reasons, list):
            fields[key] = explain(location, reasons)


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
