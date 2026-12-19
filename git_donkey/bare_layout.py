"""Supply Git and user-state inputs for bare worktree placement.

Read the principal remote's fetch URL and extract its repository component,
excluding credentials and the final ``.git`` suffix. The Git adapter in
:func:`git_donkey.layout.resolve_layout` expands ``BARE_ROOT`` under
``~/.local/state/git-donkey/worktrees`` and supplies both values to
``default_worktrees_root``. That policy uses the bare directory's parent
name when the URL yields no usable component.
"""

from __future__ import annotations

import re
import typing as typ
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from git_donkey import helpers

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
    remote = helpers._first_remote(repo)
    if remote is None:
        return ""
    return remote.config_reader.get("url", fallback="")
