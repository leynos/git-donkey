"""Read the parent pull request a child body claims in its shared record.

The body is read as prose and parsed by :mod:`git_donkey.wheresat_shared_record`;
this module puts the claim to the forge and turns an unreadable or ambiguous
record into a fault rather than walking on to a weaker rung.
"""

from __future__ import annotations

import typing as typ

from git_donkey import stack_records, wheresat_shared_record
from git_donkey.stack_records import identity_text
from git_donkey.wheresat_errors import WheresatGitHubError
from git_donkey.wheresat_gates import short_commit
from git_donkey.wheresat_ladder import (
    ParentIdentification,
    answered,
    faulted,
    read_pull_request,
)

if typ.TYPE_CHECKING:
    from git_donkey.wheresat_github import WheresatGitHub
    from git_donkey.wheresat_records import ParentPullRequest


def claimed_parent(
    port: WheresatGitHub,
    child: ParentPullRequest,
) -> ParentIdentification | None:
    """Return the parent the child's pull request body claims, if it claims one.

    The body is read as prose, and what it claims is a candidate like every
    other rung: the pull request it names is read from the forge and reported as
    the parent only because the address came from the child's own author. The
    parse rides back on the identification so the collection phase can credit
    the claim without reading the body a second time — collection has no forge,
    and a body read twice is a body two phases could read differently.

    A claim that cannot be read, and one that supports several readings, are
    faults rather than a reason to walk on: the author named a parent and this
    run cannot take the naming up, so the answer below would be the weakest
    rung's rather than the one the author was after.

    Parameters
    ----------
    port : WheresatGitHub
        Forge the body is read from and the claim is put to.
    child : ParentPullRequest
        The child's own pull request, whose body carries the claim.

    Returns
    -------
    ParentIdentification | None
        The claimed parent's payload, or the fault to report; ``None`` when the
        body claims no parent at all, which sends the walk on to the commits the
        child inherited.

    """
    try:
        body = port.pull_request_body(child.identity)
    except WheresatGitHubError as exc:
        return faulted(
            f"the body of {identity_text(child.identity)} could not be read: {exc}",
            "github_api_error",
        )
    claim = wheresat_shared_record.parse_shared_record(body)
    match claim:
        case wheresat_shared_record.SharedRecordAbsent():
            return None
        case wheresat_shared_record.SharedRecordMalformed(reason=reason):
            return faulted(
                f"the shared record in the body of {identity_text(child.identity)} "
                f"could not be read: {reason}",
                "stack_record_malformed",
            )
        case wheresat_shared_record.SharedRecordAmbiguous(records=readings):
            return faulted(_ambiguous_claim(child, readings), "stack_record_malformed")
        case wheresat_shared_record.SharedRecord(parent=parent):
            return _read_claimed(port, parent, claim)
    return None


def _read_claimed(
    port: WheresatGitHub,
    parent: stack_records.PullRequestIdentity,
    claim: wheresat_shared_record.SharedRecord,
) -> ParentIdentification:
    """Return the pull request a claim names, read from the forge.

    The claim is handed back with the answer rather than paraphrased into it, so
    the collection phase credits the boundary the body's author wrote and not
    this run's reading of it.

    Parameters
    ----------
    port : WheresatGitHub
        Forge the claimed pull request is read from.
    parent : stack_records.PullRequestIdentity
        The pull request the body names as the child's stack parent.
    claim : wheresat_shared_record.SharedRecord
        The reading the parent was named in, which rides back with the answer.

    Returns
    -------
    ParentIdentification
        The claimed parent's payload, or the fault reading it produced.

    """
    read = read_pull_request(port, parent)
    if isinstance(read, ParentIdentification):
        return read
    return answered(read, "found", shared=claim)


def _ambiguous_claim(
    child: ParentPullRequest,
    records: tuple[wheresat_shared_record.SharedRecord, ...],
) -> str:
    """Return the refusal of a body that supports more than one reading.

    Every reading the body supports is named, because the person who can settle
    the disagreement is the one who pasted the block, and a refusal that named
    only the reading this run happened to take first would send them to look for
    a second block they were not told about.

    Parameters
    ----------
    child : ParentPullRequest
        The child's own pull request, whose body carries the readings.
    records : tuple[wheresat_shared_record.SharedRecord, ...]
        The readings the body supports, in the order it gives them.

    Returns
    -------
    str
        The refusal, naming every reading it will not choose among.

    """
    readings = "; ".join(
        f"{identity_text(record.parent)} with boundary {short_commit(record.boundary)}"
        for record in records
    )
    return (
        f"the shared record in the body of {identity_text(child.identity)} names "
        f"more than one reading, and this run will not choose among them: "
        f"{readings}; leave one reading in the body, or name the parent pull "
        "request explicitly"
    )
