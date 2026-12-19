"""Project typed scratch results into the command's JSON vocabulary.

Translate identifiers, retention instants and error classes at the CLI
boundary. Creation reports expose selected fields from the installed
manifest, leaving arbitrary owner metadata out of the stream.
"""

import datetime as dt
from pathlib import Path

from git import GitError

from git_donkey.scratch_inspect import explain
from git_donkey.scratch_manifest import Manifest
from git_donkey.scratch_review import RecoveryAuthorizationError
from git_donkey.scratch_store import MoveRefusedError, Task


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


def _project(root: Path, fields: list[tuple[str, object]]) -> dict[str, object]:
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
        case RecoveryAuthorizationError():
            message = "Recovery removal requires --authorize-recovery"
        case MoveRefusedError():
            message = ", ".join(explain(exc.source, exc.reasons))
        case _:
            message = str(exc)
    return {"error": message, "error_kind": _error_kind(exc)}
