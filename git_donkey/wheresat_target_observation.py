"""Keep target identity and reflog observations consistent across collection.

Request resolution captures the initial opaque observation. This orchestration
module compares it around the complete fork-point query, including target
checks. The graph adapter owns the encoding and query-local consistency.
Tombstones keep their own identity and bypass named-target comparisons.
"""

from __future__ import annotations

import typing as typ

from git_donkey.wheresat_errors import WheresatGraphError

if typ.TYPE_CHECKING:
    from git_donkey.stack_record_ports import RefName
    from git_donkey.wheresat_ports import WheresatGraph
    from git_donkey.wheresat_records import BoundaryRequest, RefObservation


def fork_point(
    graph: WheresatGraph,
    request: BoundaryRequest,
    *,
    target_ref: RefName | None,
    ref: RefName,
) -> str | None:
    """Read a fork point within the target's pre-resolution observation.

    Parameters
    ----------
    graph : WheresatGraph
        Port providing history and opaque reflog observations.
    request : BoundaryRequest
        Pinned target and its pre-resolution observation.
    target_ref : RefName | None
        Ref identifying the named target, or ``None`` for an object ID.
    ref : RefName
        Ref whose fork point is sought, including a tombstone ref.

    Returns
    -------
    str | None
        Stable fork-point candidate, or no candidate when the source has none.

    Raises
    ------
    WheresatGraphError
        If the target or its observation changes, or an observation failed.

    """

    def check_target() -> None:
        """Reject a moved target without imposing its identity on tombstones."""
        if ref == target_ref and graph.resolve(ref) != request.target:
            message = f"target {ref} moved during fork-point collection"
            raise WheresatGraphError(message)

    observation = request.target_observation if ref == target_ref else None
    _check_target_observation(graph, ref, observation)
    check_target()
    answer = graph.fork_point(ref, request.child_tip)
    check_target()
    _check_target_observation(graph, ref, observation)
    return answer


def _check_target_observation(
    graph: WheresatGraph, ref: RefName, observation: RefObservation | None
) -> None:
    """Require the target's pre-resolution observation to cover the whole query."""
    if observation is None:
        return
    if observation.failure is not None:
        raise WheresatGraphError(observation.failure)
    if graph.reflog_snapshot(ref) != observation.snapshot:
        message = f"target reflog of {ref} changed since target resolution"
        raise WheresatGraphError(message)
