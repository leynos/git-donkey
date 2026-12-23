"""Replaceable collaborators injected at the ``git wheresat`` command boundary.

The dependency value object lives apart from the command run so the command's
write and read port factories, repository, graph, and forge form one explicit
configuration surface. The command re-exports it from :mod:`git_donkey.wheresat`
for callers that already import it there.
"""

from __future__ import annotations

import dataclasses
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import datetime as dt

    from git import Repo

    from git_donkey import stack_record_ports
    from git_donkey.wheresat_ports import (
        WheresatGitHub,
        WheresatGraph,
        WheresatRefReader,
        WheresatRefWriter,
    )

__all__ = ["WheresatDependencies"]


@dataclasses.dataclass(frozen=True, slots=True)
class WheresatDependencies:
    """Replaceable collaborators injected at the command's boundary.

    Parameters
    ----------
    repo : git.Repo | None, optional
        Repository to read. The current directory's repository is used when it
        is omitted.
    graph : WheresatGraph | None, optional
        Read-only history questions. A Git-backed graph over ``repo`` is used
        when it is omitted.
    github : WheresatGitHub | None, optional
        Forge the run consults. ``None`` opens the real forge unless the run
        is offline.
    ref_reader : collections.abc.Callable[[Repo], WheresatRefReader] | None, optional
        Factory for the read-only ref cache reader. ``None`` uses the
        Git-backed reader.
    ref_writer : collections.abc.Callable[[Repo], WheresatRefWriter] | None, optional
        Factory for the ref writer used when a fetch or retention needs one.
        ``None`` uses the Git-backed writer.
    record_writer : collections.abc.Callable[
        [Repo], stack_record_ports.StackRecordRefresher
    ] | None, optional
        Factory for the record writer used when a recording run needs one.
        ``None`` uses the Git-backed writer.

    clock : collections.abc.Callable[[], datetime.datetime] | None, optional
        UTC refresh observation port. ``None`` selects the named production UTC
        adapter at command composition without reading the clock yet.

    """

    repo: Repo | None = None
    graph: WheresatGraph | None = None
    github: WheresatGitHub | None = None
    ref_reader: cabc.Callable[[Repo], WheresatRefReader] | None = None
    ref_writer: cabc.Callable[[Repo], WheresatRefWriter] | None = None
    record_writer: (
        cabc.Callable[[Repo], stack_record_ports.StackRecordRefresher] | None
    ) = None
    clock: cabc.Callable[[], dt.datetime] | None = None
