"""The diff reads the Git port delegates to: patch IDs and per-path changes.

Two questions ``git wheresat`` asks of Git are diffs rather than history reads.
``cumulative_patch_identifier`` asks for one stable identifier for a whole
range's diff, which is what compares a replay range with the patch a parent
landed. ``changed_paths`` asks for each changed path's before-and-after state
from Git's raw diff, which is what lets gate 7 compare a single commit that
combines landed work with child work even when its patch identifier differs
from the landing's.

They live here rather than in :mod:`git_donkey.wheresat_graph` because they
are the substantial part of the read-only port's line count and share one
concern: turning Git's diff output into a value the gates can compare. The
port delegates to them, so a caller still asks the port rather than this module.

The raw diff is read with ``--no-renames``, so a rename is reported as a
deletion and an addition and both paths are named; ``-z`` separates unquoted
path names with NUL bytes, so a path holding whitespace or newlines is read as
one name instead of being quoted or split.
"""

from __future__ import annotations

import tempfile
import typing as typ

from git.compat import defenc

from git_donkey._constants import GIT_ANSWERED_YES, OFFLINE_GIT_ENV
from git_donkey.wheresat_errors import WheresatGraphError
from git_donkey.wheresat_git_failures import failure_line
from git_donkey.wheresat_records import PathChange

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git import Repo

_ABSENT_MODE: typ.Final = "000000"
"""Mode Git's raw diff reports for a side where the path is absent."""

_RAW_STATUSES: typ.Final = frozenset({"A", "D", "M", "T"})
"""Raw-diff statuses a commit-to-commit comparison can report without renames."""

_RAW_HEADER_FIELDS: typ.Final = 5
"""Fields in a raw-diff header: two modes, two blob IDs and a status."""


def cumulative_patch_identifier(
    repo: Repo,
    base: str,
    tip: str,
    *,
    offline: bool = False,
) -> str | None:
    """Return one stable patch identifier for the whole ``base..tip`` diff.

    The comparison that matters for a squash is cumulative: a squash commit
    is an N-to-1 relationship whose diff equals the combined diff of every
    commit above the boundary, so one identifier is computed for the range and
    never one per commit. ``--no-ext-diff`` and ``--no-color`` keep the diff in
    the plain form ``git patch-id`` reads: a configured external diff prints a
    formatted view, and colour for a pipe gets escape sequences among the hunks.
    Either leaves the pipeline with nothing.

    Parameters
    ----------
    repo : Repo
        Repository the range is read in.
    base : str
        Commit the range excludes.
    tip : str
        Commit the range ends at.
    offline : bool, optional
        Whether Git must refuse a lazy fetch from a promisor remote.

    Returns
    -------
    str | None
        The identifier Git reports for the range's cumulative diff, or ``None``
        when the range's trees are identical and so there is no diff to
        identify.

    Raises
    ------
    WheresatGraphError
        If Git cannot diff the range or cannot identify the patch.

    """
    patch = _range_diff(repo, base, tip, offline=offline)
    if not patch.strip():
        return None
    return _patch_identifier(repo, patch, f"{base}..{tip}", offline=offline)


def changed_paths(
    repo: Repo,
    base: str,
    tip: str,
    *,
    offline: bool = False,
) -> cabc.Mapping[str, PathChange]:
    """Return each changed path's state before and after ``base..tip``.

    The read is Git's raw diff, so a path's state is its mode and blob object ID
    rather than its text: a mode-only change still reports both states, a
    rename is split into a deletion and an addition so both paths are named,
    and two diffs that make the same change to one path compare equal however
    their patch identifiers differ.

    Parameters
    ----------
    repo : Repo
        Repository the diff is read in.
    base : str
        Commit the diff starts at.
    tip : str
        Commit the diff ends at.
    offline : bool, optional
        Whether Git must refuse a lazy fetch from a promisor remote.

    Returns
    -------
    collections.abc.Mapping[str, PathChange]
        One entry per path whose state differs, with ``None`` on the side where
        the path is absent.

    Raises
    ------
    WheresatGraphError
        If Git cannot diff the range or reports a raw diff this module cannot
        read.

    """
    status, output, stderr = repo.git.diff(
        "--raw",
        "--no-renames",
        "--no-abbrev",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--ignore-submodules=none",
        "-z",
        "--end-of-options",
        base,
        tip,
        with_extended_output=True,
        with_exceptions=False,
        env=OFFLINE_GIT_ENV if offline else None,
    )
    if status != GIT_ANSWERED_YES:
        reported = failure_line(stderr, status)
        msg = f"cannot read the changes {base}..{tip} makes: {reported}"
        raise WheresatGraphError(msg)
    return _raw_changes(str(output), where=f"{base}..{tip}")


def _range_diff(repo: Repo, base: str, tip: str, *, offline: bool = False) -> str:
    """Return the patch that turns ``base``'s tree into ``tip``'s."""
    status, output, stderr = repo.git.diff(
        "--no-ext-diff",
        # ``--no-ext-diff`` keeps a configured external diff out of the
        # pipeline but not ``textconv``, which replaces a blob's text before
        # the diff is computed: a converter that maps two revisions to one
        # rendering makes a real change compare equal, and the patch
        # comparison would read that as a range that changed nothing.
        "--no-textconv",
        "--no-color",
        "--ignore-submodules=none",
        "--full-index",
        "--end-of-options",
        base,
        tip,
        with_extended_output=True,
        with_exceptions=False,
        env=OFFLINE_GIT_ENV if offline else None,
    )
    if status != GIT_ANSWERED_YES:
        reported = failure_line(stderr, status)
        msg = f"cannot diff {base} against {tip}: {reported}"
        raise WheresatGraphError(msg)
    return str(output)


def _patch_identifier(
    repo: Repo,
    patch: str,
    where: str,
    *,
    offline: bool = False,
) -> str | None:
    """Return the identifier ``git patch-id`` reports for ``patch``."""
    # The patch is staged in an unnamed temporary file because patch-id reads
    # it from standard input, and GitPython hands that input to the process as
    # an open file rather than as a buffer it writes itself. A storage failure
    # at either step is a fault of this module rather than an answer about the
    # repository, so it is raised as one: the deep scan's change-pass handler
    # keeps the tree matches it already found when it catches a graph fault,
    # and an ``OSError`` would escape that handler and abort the command.
    try:
        with tempfile.TemporaryFile() as staged:
            staged.write(patch.encode(defenc, errors="surrogateescape"))
            staged.seek(0)
            status, output, stderr = repo.git.patch_id(
                "--stable",
                istream=staged,
                with_extended_output=True,
                with_exceptions=False,
                env=OFFLINE_GIT_ENV if offline else None,
            )
    except OSError as exc:
        msg = f"cannot identify the patch {where} introduces: could not stage it: {exc}"
        raise WheresatGraphError(msg) from exc
    if status != GIT_ANSWERED_YES:
        reported = failure_line(stderr, status)
        msg = f"cannot identify the patch {where} introduces: {reported}"
        raise WheresatGraphError(msg)
    fields = str(output).split()
    return fields[0] if fields else None


def _raw_changes(output: str, *, where: str) -> cabc.Mapping[str, PathChange]:
    """Parse ``git diff --raw -z`` output into each path's before and after state.

    The raw format is repeated pairs of NUL-terminated tokens: a header such as
    ``:100644 100644 <old> <new> M`` and then the unquoted path. Anything that
    does not parse as exactly such a pair is a fault rather than a silently
    dropped path: a change this module misread would read as a path the landing
    never touched.

    Returns
    -------
    collections.abc.Mapping[str, PathChange]
        One entry per path, with the absent side represented by ``None``.

    Raises
    ------
    WheresatGraphError
        If the output is not a sequence of raw-diff header and path pairs.

    """
    tokens = output.split("\0")
    # A trailing NUL leaves one empty token after the last path.
    if tokens and not tokens[-1]:
        tokens.pop()
    if len(tokens) % 2:
        msg = f"cannot read the raw changes {where}: odd number of tokens"
        raise WheresatGraphError(msg)
    changes: dict[str, PathChange] = {}
    for index in range(0, len(tokens), 2):
        path, change = _raw_change(tokens[index], tokens[index + 1], where=where)
        changes[path] = change
    return changes


def _raw_change(header: str, path: str, *, where: str) -> tuple[str, PathChange]:
    """Parse one raw-diff header and path pair into a path and its change.

    Returns
    -------
    tuple[str, PathChange]
        The path and the state change the header describes.

    Raises
    ------
    WheresatGraphError
        If the header is not a raw-diff header this module can read.

    """
    fields = header.removeprefix(":").split(" ")
    if not header.startswith(":") or not _is_raw_header(fields):
        msg = f"cannot read the raw changes {where}: malformed header {header!r}"
        raise WheresatGraphError(msg)
    old_mode, new_mode, old_blob, new_blob, _status = fields
    before = None if old_mode == _ABSENT_MODE else (old_mode, old_blob)
    after = None if new_mode == _ABSENT_MODE else (new_mode, new_blob)
    return path, PathChange(before=before, after=after)


def _is_raw_header(fields: list[str]) -> bool:
    """Return whether ``fields`` is a raw-diff header this module can read."""
    if len(fields) != _RAW_HEADER_FIELDS:
        return False
    return fields[4] in _RAW_STATUSES
