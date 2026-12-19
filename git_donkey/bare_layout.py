"""Read the Git and user-state inputs for a bare worktree collection."""

from __future__ import annotations

import re
import typing as typ
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

if typ.TYPE_CHECKING:
    from git import Repo

BARE_ROOT = Path("~/.local/state/git-donkey/worktrees")


def _remote_name(url: str) -> str:
    """Extract a single repository component without retaining URL credentials."""
    try:
        # Git also accepts scp-like host:path, which has no URL authority.
        path = urlsplit(url).path if "://" in url else re.sub(r"^[^/:]+:", "", url)
    except ValueError:
        return ""
    # PurePosixPath normalises a terminal dot to its parent.
    if re.search(r"(?:^|/)\./*$", path):
        return ""
    component = PurePosixPath(path)
    name = component.stem if component.suffix == ".git" else component.name
    if name in {".", "..", ".git"} or not name.isprintable():
        return ""
    if "@" in name or "\\" in name:
        return ""
    return name


def _first_fetch_url(repo: Repo) -> str:
    """Use the principal fetch remote, even when another remote is named origin."""
    remotes = repo.remotes
    if not remotes:
        return ""
    return remotes[0].config_reader.get("url", fallback="")
