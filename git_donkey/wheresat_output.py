"""Standard-output writing for ``git wheresat`` at the command edge.

The report module renders values; this module owns the last step of putting a
rendered assessment or a usage failure onto the command's streams.
"""

from __future__ import annotations

import dataclasses
import sys
import typing as typ

from git_donkey import (
    helpers,
    wheresat_parent_head,
    wheresat_records,
    wheresat_report,
    wheresat_run_policy,
)
from git_donkey._constants import GIT_WHERESAT_PREFIX
from git_donkey.wheresat_errors import (
    DefaultBranchError,
    DetachedHeadError,
    ExpectedOldMismatchError,
    ExpectedOldRequiredError,
    ExpectedOldWithoutAnchorError,
    InvalidBranchNameError,
    InvalidRemoteNameError,
    NoRemoteError,
    ParentSyntaxError,
    WheresatRequestError,
    WheresatUsageError,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_NO_FETCH: typ.Final = (
    "the parent's head was not fetched: --no-fetch was given and the durable "
    "cache holds no head for it; the cache is filled by a run that may fetch, "
    "so run once without --no-fetch to fill it"
)
"""Operator wording for a run that declined to fetch and missed the cache."""

_NO_REMOTE: typ.Final = (
    "the parent's head was not fetched: no configured remote names "
    "{repository}, the repository the pull request's head lives in, so the "
    "head could not be fetched from its own repository; add that repository as "
    "a remote, or pass --offline to work from local evidence alone"
)
"""Operator wording for a head no configured remote can fetch."""

_NO_HEAD: typ.Final = (
    "the parent's head was not fetched: {pull_request} could not be fetched from "
    "the remote {remote!r} and the run has no evidence of where the parent's "
    "work begins without it"
)
"""Operator wording for a head no source ref supplied."""

_NO_HEAD_REF: typ.Final = (
    "the parent's head was not fetched: the cache ref for a parent in "
    "{repository} cannot be built, because GitHub allows a repository name "
    "that begins with a dot and Git allows no ref component that does, so the "
    "run has no evidence of where the parent's work begins"
)
"""Operator wording for a parent whose cache ref cannot be named."""

_MOVED_HEAD: typ.Final = (
    "the parent's head was not used: {pull_request} reports its head as "
    "{reported} but fetching it produced {fetched}, so the head moved while the "
    "run was reading it; run again to read the pull request as it now is"
)
"""Operator wording for a fetched head the payload no longer names."""


def parent_head_fault_text(fault: wheresat_parent_head.ParentHeadFault) -> str:
    """Return operator wording for a domain parent-head fault.

    Parameters
    ----------
    fault : wheresat_parent_head.ParentHeadFault
        Domain fault produced by the parent-head fetch.

    Returns
    -------
    str
        Wording naming any command-line choice that caused or could resolve
        the refusal.

    """
    kind = fault.kind
    if kind is wheresat_parent_head.ParentHeadFaultKind.NOT_REQUESTED:
        return _NO_FETCH
    if kind is wheresat_parent_head.ParentHeadFaultKind.NO_REMOTE:
        return _NO_REMOTE.format(repository=fault.repository)
    if kind is wheresat_parent_head.ParentHeadFaultKind.UNNAMEABLE_CACHE:
        return _NO_HEAD_REF.format(repository=fault.repository)
    if kind is wheresat_parent_head.ParentHeadFaultKind.MOVED_HEAD:
        return _MOVED_HEAD.format(
            pull_request=fault.pull_request,
            reported=fault.reported,
            fetched=fault.fetched,
        )
    reason = _NO_HEAD.format(pull_request=fault.pull_request, remote=fault.remote)
    reported = "; ".join(fault.failures)
    return f"{reason}: {reported}" if reported else reason


def _request_failure_text(error: WheresatRequestError) -> str | None:
    """Return operator wording for a request error, or None when none applies."""
    match error:
        case DetachedHeadError():
            return f"{error}; name one with --branch"
        case InvalidBranchNameError():
            return f"--branch cannot name a branch: {error.reason}"
        case InvalidRemoteNameError():
            return f"--remote cannot name a remote: {error.reason}"
        case NoRemoteError() | DefaultBranchError():
            return f"{error}; pass --onto to name the replay target"
        case ParentSyntaxError():
            return f"--parent must be OWNER/REPOSITORY#NUMBER, not {error.value!r}"
        case _:
            return None


def _usage_error_text(error: WheresatUsageError) -> str:
    """Return operator wording for a record-write or command usage error."""
    match error:
        case ExpectedOldRequiredError():
            return (
                "an expected old object ID is required: the branch "
                f"{error.branch!r} already has a stack record whose anchor ref "
                f"is {error.anchor}; pass --expected-old with that commit to "
                "replace it"
            )
        case ExpectedOldWithoutAnchorError():
            return (
                "--expected-old was given, but the branch "
                f"{error.branch!r} has no stack-base ref; there is nothing to "
                "replace"
            )
        case ExpectedOldMismatchError():
            return (
                "--expected-old does not match: the branch "
                f"{error.branch!r} holds {error.anchor}, not {error.expected}"
            )
        case _:
            return str(error)


def usage_failure_text(error: WheresatRequestError | WheresatUsageError) -> str:
    """Return operator wording for any domain usage failure.

    Parameters
    ----------
    error : wheresat_errors.WheresatRequestError | wheresat_errors.WheresatUsageError
        Request or usage error raised by the command's domain use cases.

    Returns
    -------
    str
        The wording to report to the operator.

    """
    match error:
        case WheresatRequestError():
            return _request_failure_text(error) or str(error)
        case _:
            return _usage_error_text(error)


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
            wheresat_report.render_error_json(wheresat_run_policy.EXIT_USAGE, message)
        )
    else:
        helpers._eprint(f"{GIT_WHERESAT_PREFIX}: {message}")
