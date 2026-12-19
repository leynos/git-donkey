"""Turning one failed Git command into the line a domain message can carry.

Git's own diagnostics are the only detail an operator can act on when a read
fails, and a read that fails is reported as indeterminate rather than read as a
negative answer (INV-5). The Git adapter modules share this one renderer so a
failure in any of them is worded the same way, and the pure error vocabulary
stays free of Git command wording.
"""

from __future__ import annotations


def failure_line(stderr: str, status: object) -> str:
    """Return the most specific line Git reported for a failed command.

    Parameters
    ----------
    stderr : str
        What the command wrote to standard error.
    status : object
        Exit status the command reported. It is typed loosely because
        GitPython types its exit status as a union wide enough to hold the
        message a command-not-found failure carries, and only its rendering
        matters here.

    Returns
    -------
    str
        The first line Git reported, or the exit status when it reported
        nothing.

    """
    lines = (stderr or "").strip().splitlines()
    if lines:
        return lines[0]
    return f"git exited with status {status}"
