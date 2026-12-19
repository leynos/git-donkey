"""Standard-output writing for ``git wheresat`` at the command edge.

The report module renders values; this module owns the last step of putting a
rendered assessment or a usage failure onto the command's streams.
"""

from __future__ import annotations

import dataclasses
import sys
import typing as typ

from git_donkey import helpers, wheresat_records, wheresat_report
from git_donkey._constants import GIT_WHERESAT_PREFIX

if typ.TYPE_CHECKING:
    import collections.abc as cabc


@dataclasses.dataclass(frozen=True, slots=True)
class OutputStyle:
    """The output form a run asked for."""

    json_output: bool = False
    explain: bool = False


def write_assessment(
    assessment: wheresat_records.Assessment,
    request: wheresat_records.BoundaryRequest,
    *,
    style: OutputStyle,
    warnings: cabc.Sequence[str],
) -> None:
    """Write the assessment to standard output in the form the run asked for."""
    if style.json_output:
        rendered = wheresat_report.render_json(assessment, request, warnings=warnings)
    else:
        rendered = wheresat_report.render_text(
            assessment, request, explain=style.explain, warnings=warnings
        )
    sys.stdout.write(rendered)


def write_failure(*, json_output: bool, message: str) -> None:
    """Write a usage or environment failure to the stream the run asked for."""
    if json_output:
        sys.stdout.write(
            wheresat_report.render_error_json(wheresat_report.EXIT_USAGE, message)
        )
    else:
        helpers._eprint(f"{GIT_WHERESAT_PREFIX}: {message}")
