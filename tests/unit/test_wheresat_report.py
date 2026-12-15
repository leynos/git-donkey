"""The subjects the ``git wheresat`` report suites render, shared beside them.

The report is the command's user-visible contract, so its suites pin one
subject each: the text report and its snapshots in
``test_wheresat_report_text``, what the machine envelope carries in
``test_wheresat_report_envelope``, the plan it asks a user to paste in
``test_wheresat_report_plan``, and the warnings a replay cannot run under in
``test_wheresat_report_warnings``.

What they share is stated here and nowhere else: the cases a report can be
rendered from, the accessors that read one rendered report, and the two
assessments — established and refused — that a literal assertion is written
against. Nothing here opens a repository. The report is a projection of an
assessment and a request, and the assessments come from the same builders the
policy suite weighs, so a rendering defect is reported as a rendering defect
rather than as a disagreement about evidence.
"""

from __future__ import annotations

import json
import typing as typ

from git_donkey import wheresat_report as report
from git_donkey.wheresat_records import (
    Assessment,
    BoundaryRequest,
    Established,
    EvidenceKind,
    GateName,
    GateOutcome,
    Unresolved,
)
from tests.unit.wheresat_candidates import (
    FORK_POINT_SOURCE,
    MERGE_BASE_SOURCE,
    RECORD_SOURCE,
    attested,
    derived,
)
from tests.unit.wheresat_helpers import (
    OLD_BASE,
    OTHER_BASE,
    Case,
    assessment_of,
    parented,
    permissive,
)
from tests.unit.wheresat_spoilers import spoiled
from tests.unit.wheresat_variants import (
    long_replay_range,
    truncated_history,
    truncated_replay_range,
    unconsulted_parent,
    with_candidates,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

type _Builder = cabc.Callable[[], Case]
"""A named case, built on demand so each example gets its own."""

_OBSTACLES: typ.Final = 2
"""The obstacles the warning case plants: a cherry-pick, and uncommitted files."""

# One case per verdict a completed run can reach, including the verdict of a
# run that found nothing at all to weigh. The refusal is rendered twice, because
# a run can reach it two ways: a gate that answered against the only candidate,
# and two candidates the gates left at one tier, where refusing to choose
# between them is the answer.
_CASES: typ.Final[cabc.Mapping[str, _Builder]] = {
    "established": permissive,
    "established-with-parent": parented,
    "unresolved": lambda: spoiled(GateName.PARENT_MERGED, GateOutcome.FAILED),
    "unresolved-ambiguous": lambda: with_candidates(
        permissive(),
        derived(OLD_BASE, EvidenceKind.MERGE_BASE, source=MERGE_BASE_SOURCE),
        derived(OLD_BASE, EvidenceKind.FORK_POINT, source=FORK_POINT_SOURCE),
        derived(OTHER_BASE, EvidenceKind.MERGE_BASE, source=MERGE_BASE_SOURCE),
        derived(OTHER_BASE, EvidenceKind.FORK_POINT, source=FORK_POINT_SOURCE),
    ),
    "indeterminate": unconsulted_parent,
    "nothing-found": lambda: with_candidates(permissive()),
}


def _rendered(name: str, *, explain: bool = False) -> str:
    """Return the text report the named case renders."""
    case = _CASES[name]()
    return report.render_text(assessment_of(case), case.request, explain=explain)


def _envelope(name: str) -> dict[str, object]:
    """Return the envelope the named case renders, parsed."""
    case = _CASES[name]()
    return json.loads(report.render_json(assessment_of(case), case.request))


def _gates(payload: dict[str, object]) -> list[dict[str, object]]:
    """Return the gate table a parsed envelope carries.

    Returns
    -------
    list[dict[str, object]]
        One object per gate, which is the shape a consumer reads: the envelope
        is untyped JSON, so the shape is asserted here rather than assumed.

    """
    gates = payload["gates"]
    assert isinstance(gates, list), "every envelope lists its gate table"
    return gates


def _side(payload: dict[str, object], name: str) -> dict[str, object]:
    """Return one side of the partition a parsed envelope carries.

    Parameters
    ----------
    payload : dict[str, object]
        Parsed envelope.
    name : str
        ``included`` or ``excluded``.

    Returns
    -------
    dict[str, object]
        The side's object, whose shape is asserted here for the same reason
        :func:`_gates` asserts its own: the envelope is untyped JSON.

    """
    side = payload[name]
    assert isinstance(side, dict), "every envelope carries both sides of the partition"
    return side


_HOSTILE_NAME: typ.Final = "x$(cmd)"
"""A branch name a shell would expand, and which Git allows as a ref."""


def _x_dollar_cmd(line: str) -> bool:
    """Return whether a rendered command names the hostile branch.

    Returns
    -------
    bool
        Whether the name appears anywhere in the line.

    """
    return _HOSTILE_NAME in line


def _quoted(line: str) -> bool:
    """Return whether every appearance of the hostile name in ``line`` is quoted.

    A quoted appearance is one inside a single-quoted run, which is the form
    ``shlex.quote`` emits. The check walks the line and reports an appearance
    that is outside every such run.

    Returns
    -------
    bool
        Whether every appearance of the name is inside a quoted run.

    """
    quoted = False
    index = 0
    while index < len(line):
        if line[index] == "'":
            quoted = not quoted
        elif not quoted and line.startswith(_HOSTILE_NAME, index):
            return False
        index += 1
    return True


def _established() -> tuple[Established, BoundaryRequest]:
    """Return the established assessment and the request it was made for."""
    case = permissive()
    assessment = assessment_of(case)
    assert isinstance(assessment, Established), "the case is built to establish"
    return assessment, case.request


def _refused() -> tuple[Unresolved, BoundaryRequest]:
    """Return a refusal and the request it was made for."""
    case = spoiled(GateName.PARENT_MERGED, GateOutcome.FAILED)
    assessment = assessment_of(case)
    assert isinstance(assessment, Unresolved), "the case is built to refuse"
    return assessment, case.request


def _generated(name: str) -> tuple[Assessment, BoundaryRequest]:
    """Return the named case's assessment and the request behind it."""
    case = _CASES[name]()
    return assessment_of(case), case.request


# One case per way a listing is rendered short: two ranges the run saw cut, one
# the report abbreviates itself, and one whose candidate lost to a record. Each
# is named, because a snapshot named after the position it was asserted in
# pins nothing: reorder the loop and every case is compared against the
# rendering of another.
_TRUNCATION_CASES: typ.Final[cabc.Mapping[str, _Builder]] = {
    "truncated-replay-range": truncated_replay_range,
    "truncated-history": truncated_history,
    "long-replay-range": lambda: long_replay_range(report.RENDER_COMMIT_LIMIT + 1),
    "outranked-candidate": lambda: with_candidates(
        permissive(),
        attested(OLD_BASE, source=RECORD_SOURCE),
        derived(OTHER_BASE),
    ),
}
