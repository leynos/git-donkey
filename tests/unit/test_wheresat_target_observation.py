"""One observation spans target resolution and later fork-point evidence.

The snapshot remains opaque to the request and collector. These cases check
ordering and failure propagation without requiring either unit to know Git's
reflog encoding. Real Git races are exercised by the integration suite.
"""

from __future__ import annotations

import typing as typ
from unittest import mock

import pytest

from git_donkey import wheresat_collect, wheresat_ports, wheresat_request
from git_donkey.stack_record_ports import RefName
from git_donkey.wheresat_errors import WheresatGraphError
from git_donkey.wheresat_records import RefObservation

_REF = RefName("refs/heads/main")


def test_observation_precedes_target_resolution() -> None:
    """The observation must already exist when the immutable target is read."""
    graph = mock.Mock()
    graph.ref_name.return_value = _REF
    graph.reflog_snapshot.return_value = "before"
    graph.resolve.return_value = "a" * 40
    target, ref, observation = wheresat_request._target(
        wheresat_request.ResolutionRequest(target="main"),
        typ.cast("wheresat_ports.WheresatGraph", graph),
        mock.Mock(spec=wheresat_ports.WheresatCheckout),
    )
    assert target == "a" * 40, "the pinned target must retain its resolved identity"
    assert ref == _REF, "the observation must identify the target's actual ref"
    assert observation == RefObservation("before"), (
        "the initial observation must survive"
    )
    assert graph.mock_calls == [
        mock.call.ref_name("main"),
        mock.call.reflog_snapshot(_REF),
        mock.call.resolve("main"),
    ], "the snapshot must precede the target read"


def test_snapshot_failure_is_retained_for_the_evidence_rung() -> None:
    """A snapshot read error must survive resolution without vetoing other evidence."""
    graph = mock.Mock()
    graph.ref_name.return_value = _REF
    graph.reflog_snapshot.side_effect = WheresatGraphError("reflog unreadable")
    graph.resolve.return_value = "a" * 40
    _, _, observation = wheresat_request._target(
        wheresat_request.ResolutionRequest(target="main"),
        typ.cast("wheresat_ports.WheresatGraph", graph),
        mock.Mock(spec=wheresat_ports.WheresatCheckout),
    )
    assert observation == RefObservation(None, "reflog unreadable"), (
        "resolution must retain the failure for the derived evidence rung"
    )


@pytest.mark.parametrize("snapshots", [("changed",), ("original", "changed")])
def test_collector_rejects_changes_to_the_common_observation(
    snapshots: tuple[str, ...],
) -> None:
    """Changes on either side of the query invalidate its shared observation."""
    context = mock.Mock(spec=wheresat_collect.CollectionContext)
    context.target_ref = _REF
    context.request = mock.Mock(
        target="pinned",
        child_tip="child",
        target_observation=RefObservation("original"),
    )
    context.graph = mock.Mock()
    context.graph.resolve.return_value = "pinned"
    context.graph.reflog_snapshot.side_effect = snapshots
    context.graph.fork_point.return_value = "boundary"
    with pytest.raises(WheresatGraphError, match="changed since target resolution"):
        wheresat_collect._fork_point(
            typ.cast("wheresat_collect.CollectionContext", context), _REF
        )


def test_collector_reports_the_retained_observation_failure() -> None:
    """A failed initial observation is a source fault, never positive evidence."""
    context = mock.Mock(spec=wheresat_collect.CollectionContext)
    context.target_ref = _REF
    context.request = mock.Mock(
        target_observation=RefObservation(None, "initial observation failed")
    )
    with pytest.raises(WheresatGraphError, match="initial observation failed"):
        wheresat_collect._fork_point(
            typ.cast("wheresat_collect.CollectionContext", context), _REF
        )
    context.graph.fork_point.assert_not_called()
