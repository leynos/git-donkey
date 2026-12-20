"""Refresh target storage and squash ordering through the command boundary."""

from __future__ import annotations

import datetime as dt
import typing as typ
from unittest import mock

import pytest

from git_donkey import wheresat
from git_donkey.wheresat_errors import WheresatGraphError
from git_donkey.wheresat_graph import GitWheresatGraph
from tests.integration.wheresat_helpers import Status, WheresatRun, in_directory
from tests.integration.wheresat_record_helpers import stored_record
from tests.integration.wheresat_scenarios import PULL_REQUEST, squashed

if typ.TYPE_CHECKING:
    from pathlib import Path

    from git_donkey.wheresat_records import Ancestry
    from tests.integration.wheresat_scenarios import Journey


def _run(
    journey: Journey,
    options: wheresat.WheresatOptions,
    capsys: pytest.CaptureFixture[str],
    observed: dt.datetime | None = None,
) -> WheresatRun:
    """Run with a fixed UTC observation clock through the command boundary."""
    capsys.readouterr()
    with in_directory(journey.directory):
        code = wheresat.run_git_wheresat(
            options,
            dependencies=wheresat.WheresatDependencies(
                github=journey.forge,
                clock=lambda: observed or dt.datetime(2026, 9, 1, 9, 30, tzinfo=dt.UTC),
            ),
        )
    captured = capsys.readouterr()
    return WheresatRun(code, captured.out, captured.err)


@pytest.mark.parametrize("mode", ["included", "historical", "before-landing"])
def test_refresh_then_assess_squash_order(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    mode: str,
) -> None:
    """An old replay target cannot supply refresh-time chronology after a squash."""
    historical = mode != "included"
    journey = squashed(tmp_path)
    with journey.scenario.repo() as repo:
        target = (
            repo.commit(journey.landed).parents[0].hexsha
            if historical
            else journey.trunk_tip
        )
    if mode == "before-landing":
        with journey.scenario.repo() as repo:
            repo.git.update_ref("refs/remotes/origin/main", target)
    refreshed = _run(
        journey,
        wheresat.WheresatOptions(
            record=True, onto=target, expected_old=journey.inherited_head
        ),
        capsys,
    )
    assert refreshed.exit_code == Status.ESTABLISHED, refreshed.stderr
    record = stored_record(journey.scenario)
    assert record.recorded_target == target, record
    if mode == "before-landing":
        with journey.scenario.repo() as repo:
            repo.git.update_ref("refs/remotes/origin/main", journey.trunk_tip)
    result = _run(
        journey,
        wheresat.WheresatOptions(parent=PULL_REQUEST, json=True),
        capsys,
    )
    assert result.exit_code == Status.ESTABLISHED, result.stderr
    kinds = {
        one["kind"]
        for one in typ.cast("list[dict[str, object]]", result.envelope["support"])
    }
    assert ("stack-record-refreshed" in kinds) is not historical, result.envelope
    assert "pull-request-head" in kinds, result.envelope
    assert stored_record(journey.scenario) == record, "assessment changed the record"


def test_unreadable_refresh_target_preserves_independent_agreement(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An ordering read failure cannot invalidate independent same-boundary proof."""
    journey = squashed(tmp_path)
    with journey.scenario.repo() as repo:
        target = repo.commit(journey.landed).parents[0].hexsha
    refreshed = _run(
        journey,
        wheresat.WheresatOptions(
            record=True,
            onto=target,
            expected_old=journey.inherited_head,
        ),
        capsys,
    )
    assert refreshed.exit_code == Status.ESTABLISHED, refreshed.stderr
    original = GitWheresatGraph.is_ancestor

    def fail_ordering(graph: GitWheresatGraph, left: str, right: str) -> Ancestry:
        """Fail only the additional integration-order read."""
        if (left, right) == (journey.landed, target):
            message = "refresh target is unreadable"
            raise WheresatGraphError(message)
        return original(graph, left, right)

    with mock.patch.object(GitWheresatGraph, "is_ancestor", fail_ordering):
        result = _run(
            journey,
            wheresat.WheresatOptions(parent=PULL_REQUEST, json=True),
            capsys,
        )
    assert result.exit_code == Status.ESTABLISHED, result.stderr
    assert result.envelope["oldBase"] == journey.inherited_head, result.envelope
    assert "stack-record-refreshed" not in {
        one["kind"]
        for one in typ.cast("list[dict[str, object]]", result.envelope["support"])
    }, result.envelope


@pytest.mark.parametrize("second", [29, 30, 31])
def test_forge_time_orders_refresh_without_commit_dates(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    second: int,
) -> None:
    """Strictly ordered UTC observations differ from a same-second unknown."""
    journey = squashed(tmp_path)
    with journey.scenario.repo() as repo:
        target = repo.commit(journey.landed).parents[0].hexsha
    refreshed = _run(
        journey,
        wheresat.WheresatOptions(
            record=True, onto=target, expected_old=journey.inherited_head
        ),
        capsys,
        dt.datetime(2026, 9, 1, 9, second, tzinfo=dt.UTC),
    )
    assert refreshed.exit_code == Status.ESTABLISHED, refreshed.stderr
    result = _run(
        journey, wheresat.WheresatOptions(parent=PULL_REQUEST, json=True), capsys
    )
    assert result.exit_code == Status.ESTABLISHED, result.stderr
    support = typ.cast("list[dict[str, object]]", result.envelope["support"])
    recorded = [one for one in support if one["kind"] == "stack-record-refreshed"]
    merge_minute = 30
    assert bool(recorded) is (second != merge_minute), result.envelope
    if recorded:
        expected = "derived" if second < merge_minute else "attested"
        assert recorded[0]["tier"] == expected, recorded


def test_naive_observation_clock_changes_no_record(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A broken injected clock is rejected before the existing record changes."""
    journey = squashed(tmp_path)
    before = stored_record(journey.scenario)
    result = _run(
        journey,
        wheresat.WheresatOptions(record=True, expected_old=journey.inherited_head),
        capsys,
        dt.datetime(2026, 9, 1),  # ruff: ignore[call-datetime-without-tzinfo] - deliberately invalid clock
    )
    assert result.exit_code == Status.UNUSABLE, result.stderr
    assert stored_record(journey.scenario) == before, "invalid clock changed the record"


def test_legacy_refresh_without_observation_keeps_independent_agreement(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Reading a legacy record requires no migration and invents no chronology."""
    journey = squashed(tmp_path)
    with journey.scenario.repo() as repo:
        repo.git.config(
            "--replace-all",
            f"branch.{journey.scenario.child}.stackBaseEvidence",
            "stack-record-refreshed",
        )
    result = _run(
        journey, wheresat.WheresatOptions(parent=PULL_REQUEST, json=True), capsys
    )
    assert result.exit_code == Status.ESTABLISHED, result.stderr
    support = typ.cast("list[dict[str, object]]", result.envelope["support"])
    assert all(one["kind"] != "stack-record-refreshed" for one in support), support
    assert stored_record(journey.scenario).recorded_at is None, (
        "legacy record acquired an observation"
    )
