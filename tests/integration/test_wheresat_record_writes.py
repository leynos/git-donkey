"""Write paths, refusals, and observations of ``git wheresat --record``.

These tests keep the invariant's snapshot cases from passing vacuously or
unreported: they pin the refresh that writes and agrees, the refusals that reach
the machine-readable envelope, the observations a write and a refusal emit, and
the construction that keeps a read-only run from building a writer. The
snapshot-bearing cases and the record the branch has moved past live in
``test_wheresat_record.py``.
"""

from __future__ import annotations

import dataclasses
import functools
import itertools
import typing as typ
from unittest import mock

import pytest
from git import Git, GitCommandError

from git_donkey import (
    stack_record_git,
    stack_record_ports,
    stack_records,
    stack_store,
    stack_writes,
    wheresat,
    wheresat_collect,
    wheresat_facts,
    wheresat_records,
    wheresat_refs,
    wheresat_writes,
)
from tests.integration.wheresat_helpers import (
    CHILD,
    PARENT,
    Status,
    anchor,
    configuration,
    forget_anchor,
    reading,
    run_wheresat_in,
    stacked_child,
)
from tests.integration.wheresat_record_helpers import (
    RecordTrace,
    run_record,
    stored_record,
    traced,
)
from tests.output_assertions import require_line

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from git import Repo
    from syrupy.assertion import SnapshotAssertion

    from tests.integration.wheresat_helpers import WheresatScenario
    from tests.observability_helpers import RecordingRecorder

pytestmark = [
    pytest.mark.timeout(120),
    pytest.mark.usefixtures("_fixed_commit_dates"),
]


_ANCHOR: typ.Final = stack_record_git.base_ref_path(CHILD)
"""Ref the child's record is anchored by, and the ref a refresh replaces."""

_RECORDED_FROM: typ.Final = stack_record_git.RecordKey.RECORDED_FROM.value
_EVIDENCE: typ.Final = stack_record_git.RecordKey.EVIDENCE.value
_PARENT: typ.Final = stack_record_git.RecordKey.PARENT.value
_BASE: typ.Final = stack_record_git.RecordKey.BASE.value

_EXPECTATIONS: typ.Final = ("none", "boundary", "tip")
"""The commits a run can be told the record's anchor ref holds: none, or one."""

_AGREEMENT_PAIRS: typ.Final = tuple(itertools.product((False, True), _EXPECTATIONS))
"""Every pair of anchor state and expectation the invariant ranges over.

The space is finite — whether the anchor ref is still there, crossed with what
the run is told it holds — so it is spelled out and run once per pair rather
than sampled: six cases, each of which builds a real repository and runs a real
command line, which is the same reason INV-1's matrix is parameterized rather
than generated.
"""


def _parent_value() -> str:
    """Return the parent the child's birth record names, as the store stores it."""
    return stack_record_git.render_parent(
        stack_records.StackParent(branch=PARENT, pull_request=None)
    )


def _names(scenario: WheresatScenario, expectation: str) -> str | None:
    """Return the commit ``expectation`` names, or ``None`` for no expectation.

    Parameters
    ----------
    scenario : WheresatScenario
        The checkout the expectation is named against, since both commits it
        can name are the scenario's.
    expectation : str
        One of ``_EXPECTATIONS``: no expectation, the boundary the record
        attests, or the child tip above it.

    Returns
    -------
    str | None
        The commit to pass as ``--expected-old``.

    """
    match expectation:
        case "boundary":
            return scenario.boundary
        case "tip":
            return scenario.tip
        case _:
            return None


def test_an_absent_anchor_is_written_from_the_record_that_still_carries_it(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """INV-7, ref absent: a record whose anchor is gone is anchored again.

    Configuration is authoritative for the values, so a record whose anchor was
    collected still names its boundary; writing the anchor is what makes that
    boundary reachable again. Nothing else may be written either: the boundary is
    a commit the parent branch itself reaches, so no retaining ref is owed for
    it, and the only ref the run adds is the anchor.
    """
    scenario = stacked_child(tmp_path)
    forget_anchor(scenario)
    before = reading(scenario)

    run = run_record(scenario, capsys)

    assert run.exit_code == Status.ESTABLISHED, (
        f"expected the refresh to write the anchor, not exit {run.exit_code}: "
        f"{run.stderr.strip()}"
    )
    assert anchor(scenario) == scenario.boundary, (
        "the anchor is written again, naming the boundary the record attests"
    )
    after = reading(scenario)
    assert set(after.refs) - set(before.refs) == {f"{_ANCHOR} {scenario.boundary}"}, (
        "the refresh adds the anchor and no other ref"
    )
    assert set(before.refs) - set(after.refs) == set(), "and removes none"
    values = configuration(scenario)
    assert values[_BASE] == scenario.boundary, (
        "the boundary the record attests is not moved by writing it again"
    )
    assert values[_RECORDED_FROM] == scenario.tip, (
        "the record names the child tip this run was made at"
    )
    assert values[_EVIDENCE] == stack_records.EVIDENCE_REFRESHED, (
        "and the evidence kind that says a later run re-stated it"
    )
    assert values[_PARENT] == _parent_value(), (
        "a refresh preserves the parent a previous writer stated"
    )


def test_the_refusal_reaches_the_machine_readable_envelope(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A refused write is the run's error, in the envelope a consumer reads.

    ``--json`` is the interface a later milestone's automation reads, so a
    refusal has to be the error envelope rather than prose on standard error: a
    consumer that got an established-shaped object with a null boundary could not
    tell a refusal from an empty answer.
    """
    scenario = stacked_child(tmp_path)
    before = reading(scenario)

    run = run_wheresat_in(
        scenario,
        wheresat.WheresatOptions(record=True, json=True),
        capsys,
    )

    payload = run.envelope
    assert payload["verdict"] == "error", "a refused write is reported as an error"
    assert payload["exitCode"] == Status.UNUSABLE, "with the usage status"
    assert "an expected old object ID is required" in str(payload["error"]), (
        f"and the reason it was refused, got {payload['error']!r}"
    )
    assert not before.differences(reading(scenario)), "and nothing was written"


@pytest.mark.parametrize("git_error", [False, True])
def test_a_record_read_failure_during_refresh_reaches_the_error_envelope(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    git_error: bool,
) -> None:
    """A store read failure is a usage error, not an escaping exception.

    The assessment has captured the record and established the boundary. The
    writer reads it again under the mutation lock to compare the expectation.
    A failure there must reach the same usage error envelope as any refusal.
    """
    scenario = stacked_child(tmp_path)
    before = reading(scenario)
    original_record = wheresat_writes.WheresatWrites.record
    original_read = stack_store.GitStackRecordReader.read
    during_refresh = False

    def record(
        self: wheresat_writes.WheresatWrites,
        assessment: wheresat_records.Assessment,
        *,
        requested: bool,
        expected: str | None,
    ) -> tuple[str, ...]:
        """Mark the refresh phase while delegating the original write path."""
        nonlocal during_refresh
        during_refresh = True
        try:
            return original_record(
                self,
                assessment,
                requested=requested,
                expected=expected,
            )
        finally:
            during_refresh = False

    def refuse_read(
        self: stack_store.GitStackRecordReader, branch: str
    ) -> stack_records.RecordResult:
        """Fail the record read only when the refresh asks for it."""
        if during_refresh:
            msg = "the anchor disagrees"
            if git_error:
                error = GitCommandError(["git", "config"], 128, stderr=msg)
                with mock.patch.object(Git, "config", side_effect=error, create=True):
                    return original_read(self, branch)
            raise stack_record_ports.StackRecordError(msg)
        return original_read(self, branch)

    with (
        mock.patch.object(wheresat_writes.WheresatWrites, "record", record),
        mock.patch.object(stack_store.GitStackRecordReader, "read", refuse_read),
    ):
        run = run_wheresat_in(
            scenario,
            wheresat.WheresatOptions(
                record=True, json=True, expected_old=scenario.boundary
            ),
            capsys,
        )

    payload = run.envelope
    assert payload["verdict"] == "error", "the read refusal is an error envelope"
    assert payload["exitCode"] == Status.UNUSABLE, "with the usage status"
    assert "the anchor disagrees" in str(payload["error"]), (
        f"and the reason names the read failure, got {payload['error']!r}"
    )
    assert not before.differences(reading(scenario)), "and nothing was written"


def test_a_matching_expectation_refreshes_the_record_in_place(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """INV-7, present with a matching expectation: the record is refreshed.

    The boundary does not move. The record rung is attested evidence and
    outranks anything this run could compute, so what a refresh changes is when
    the record was written from and what it names as its evidence — not where the
    branch's own work begins.
    """
    scenario = stacked_child(tmp_path)

    run = run_record(scenario, capsys, expected=scenario.boundary)

    assert run.exit_code == Status.ESTABLISHED, (
        f"expected the matching expectation to allow the write, not exit "
        f"{run.exit_code}: {run.stderr.strip()}"
    )
    assert anchor(scenario) == scenario.boundary, "the anchor is not moved"
    record = stored_record(scenario)
    assert record.base == scenario.boundary, "and the record still names it"
    assert record.recorded_from == scenario.tip, (
        "while naming the child tip the refresh was made at"
    )
    assert record.evidence == stack_records.EVIDENCE_REFRESHED, (
        "and the evidence kind a later run reads as attested"
    )
    assert record.parent == stack_records.StackParent(
        branch=PARENT, pull_request=None
    ), "and the parent the branch was born with"


@pytest.mark.parametrize(("present", "expectation"), _AGREEMENT_PAIRS)
def test_only_a_pair_that_agrees_replaces_the_record(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    present: bool,
    expectation: str,
) -> None:
    """INV-7 over the space of pairs: only a pair that agrees writes anything.

    The five cases above are examples of this property rather than the whole of
    it. The anchor ref is either there or collected, and the run is told the ref
    holds nothing, the boundary, or a commit the boundary is not; the write is
    the compare-and-swap of the two, so it proceeds exactly when they agree —
    including the create-only case, where both say the ref does not exist — and
    a pair that disagrees must leave the repository exactly as the run found it.
    A disagreeing pair that wrote anything is the failure this invariant exists
    to prevent, and it is the one a five-case matrix can only sample.

    The space is six pairs, and the matrix is exactly those six: the test is
    parametrized over every pair rather than run once over a generated sample,
    so a pair that stopped being covered would be a test that disappeared rather
    than a draw that was never made.
    """
    scenario = stacked_child(tmp_path)
    if not present:
        forget_anchor(scenario)
    before = reading(scenario)
    held = anchor(scenario)
    named = _names(scenario, expectation)
    agrees = held == named

    run = run_record(scenario, capsys, expected=named)

    if not agrees:
        assert run.exit_code == Status.UNUSABLE, (
            f"expected the pair {held!r}/{named!r} to be refused as a usage "
            f"error, not exit {run.exit_code}: {run.stdout.strip()}"
        )
        assert not before.differences(reading(scenario)), (
            f"a pair that disagrees changes nothing, and {held!r}/{named!r} "
            "changed the repository"
        )
        return
    assert run.exit_code == Status.ESTABLISHED, (
        f"expected the pair {held!r}/{named!r} to refresh the record, not exit "
        f"{run.exit_code}: {run.stderr.strip()}"
    )
    assert anchor(scenario) == scenario.boundary, (
        f"and the ref to name the boundary the record attests, {scenario.boundary}"
    )
    assert stored_record(scenario).evidence == stack_records.EVIDENCE_REFRESHED, (
        "and the record to be the run's refresh rather than the birth record "
        "the checkout already had, which would pass without a write"
    )


def test_a_refreshed_record_is_still_attested_evidence(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    recording_recorder: RecordingRecorder,
) -> None:
    """A refresh must not poison the record it wrote.

    The evidence kind a refresh stamps is read back as attested evidence by the
    next run, so a refreshed record is stronger evidence than no record rather
    than a value the reader cannot classify — which would make every later run
    indeterminate instead of established.
    """
    scenario = stacked_child(tmp_path)
    written = run_record(scenario, capsys, expected=scenario.boundary)
    assert written.exit_code == Status.ESTABLISHED, (
        f"expected the refresh to succeed, not exit {written.exit_code}"
    )
    # The write collected evidence of its own, and a birth record is attested
    # evidence, so the observations are read from here on: an assertion over
    # the whole recording would be satisfied by the write and would hold even
    # if the reread classified the refreshed record as nothing at all.
    collected_before = len(recording_recorder.observations)

    reread = run_wheresat_in(scenario, wheresat.WheresatOptions(), capsys)

    assert reread.exit_code == Status.ESTABLISHED, (
        f"expected the refreshed record to establish the boundary, not exit "
        f"{reread.exit_code}: {reread.stderr.strip()}"
    )
    observations = recording_recorder.observations[collected_before:]
    assert any(
        observation.operation == "evidence_collection"
        and observation.evidence_tier == "attested"
        for observation in observations
    ), f"expected the refreshed record to be attested evidence, got {observations}"
    assert any(
        observation.operation == "boundary_assessment"
        and observation.verdict == "established"
        for observation in observations
    ), f"expected the refreshed record to establish the boundary, got {observations}"


def test_a_refresh_is_observed_as_one_timed_write(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    recording_recorder: RecordingRecorder,
) -> None:
    """A write that happened is reported once, started then successful.

    A trace that could not count the writes would leave a reader unable to tell a
    run that recorded from one that only read, which is the one difference
    ``--record`` makes.
    """
    scenario = stacked_child(tmp_path)

    run, trace = traced(
        recording_recorder,
        functools.partial(run_record, scenario, capsys, expected=scenario.boundary),
    )

    assert run.exit_code == Status.ESTABLISHED, (
        f"expected the refresh to succeed, not exit {run.exit_code}"
    )
    written = RecordTrace(outcomes=("started", "success"), error_kinds=(), timed=True)
    assert trace == written, f"expected exactly one completed write, got {trace}"


def test_a_refused_write_is_observed_as_a_conflict(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    recording_recorder: RecordingRecorder,
) -> None:
    """A refused write is reported as the bounded failure it is.

    The error kind is what tells an operator that the record moved under the run
    rather than that the store was unusable, and it is the kind a consumer
    retries from. Nothing was written, so the write is not timed either.
    """
    scenario = stacked_child(tmp_path)

    run, trace = traced(
        recording_recorder, functools.partial(run_record, scenario, capsys)
    )

    assert run.exit_code == Status.UNUSABLE, (
        f"expected the write to be refused, not exit {run.exit_code}"
    )
    assert trace == RecordTrace(
        outcomes=("rejected",),
        error_kinds=("stack_record_conflict",),
        timed=False,
    ), f"expected the refusal to be observed as a conflict, got {trace}"


def test_only_a_write_run_builds_a_command_writer(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Only a run with a real write constructs the command's writer.

    The read-only promise (INV-1) is a property of the code only while a run
    that was asked for no write has no writer to reach for. Construction is
    counted rather than inferred: the same counting patches see no writer built
    by the read-only run and one record writer built by the recording run,
    while its durable boundary needs no ref writer for retention.
    """
    scenario = stacked_child(tmp_path)
    built_refs: list[Repo] = []
    built_records: list[Repo] = []
    original_refs = wheresat_refs.GitWheresatRefWriter
    original_records = stack_writes.GitStackRecordWriter

    def counting_refs(repo: Repo) -> wheresat_refs.GitWheresatRefWriter:
        """Record the repository, then build the ref writer."""
        built_refs.append(repo)
        return original_refs(repo)

    def counting_records(repo: Repo) -> stack_writes.GitStackRecordWriter:
        """Record the repository, then build the record writer."""
        built_records.append(repo)
        return original_records(repo)

    with (
        mock.patch.object(wheresat_refs, "GitWheresatRefWriter", counting_refs),
        mock.patch.object(stack_writes, "GitStackRecordWriter", counting_records),
    ):
        run_wheresat_in(scenario, wheresat.WheresatOptions(), capsys)
        assert not built_refs, "a read-only run builds no ref writer"
        assert not built_records, "a read-only run builds no record writer"

        run_record(scenario, capsys, expected=scenario.boundary)
    assert not built_refs, (
        "a durable boundary needs no ref writer for the recording run's retention"
    )
    assert len(built_records) == 1, (
        "and the run that was asked to record builds exactly one record writer"
    )


@pytest.mark.parametrize("phase", ["assessment", "write"])
def test_configuration_changed_during_command_is_preserved(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    snapshot: SnapshotAssertion,
    phase: str,
) -> None:
    """A same-anchor winner survives a stale command at either interleaving."""
    scenario = stacked_child(tmp_path)
    observed = stored_record(scenario)
    winner = dataclasses.replace(observed, evidence=stack_records.EVIDENCE_REFRESHED)
    original = wheresat_writes.WheresatWrites.record
    original_facts = wheresat.wheresat_facts.assemble_facts

    def change() -> None:
        """Publish the competing generation without moving the boundary."""
        with scenario.repo() as repo:
            stack_writes.GitStackRecordWriter(repo).refresh(
                winner, scenario.boundary, expected_record=observed
            )

    def during_facts(
        context: wheresat_collect.CollectionContext,
        evidence: wheresat_collect.CollectedEvidence,
    ) -> wheresat_facts.CollectedFacts:
        """Interleave a writer during assessment."""
        change()
        return original_facts(context, evidence)

    def during_write(
        self: wheresat_writes.WheresatWrites,
        assessment: wheresat_records.Assessment,
        *,
        requested: bool,
        expected: str | None,
    ) -> tuple[str, ...]:
        """Interleave a writer immediately before refresh."""
        change()
        return original(self, assessment, requested=requested, expected=expected)

    target, name, replacement = (
        (wheresat.wheresat_facts, "assemble_facts", during_facts)
        if phase == "assessment"
        else (wheresat_writes.WheresatWrites, "record", during_write)
    )
    with mock.patch.object(target, name, replacement):
        run = run_record(scenario, capsys, expected=scenario.boundary)

    assert run.exit_code == Status.UNUSABLE, run
    assert "changed during assessment" in run.stderr, run
    assert scenario.child in run.stderr, run
    assert stored_record(scenario) == winner, "the newer configuration survives"
    assert anchor(scenario) == scenario.boundary, "the anchor is unchanged"
    assert run.stderr == snapshot, "the refusal stays actionable"


@pytest.mark.parametrize("git_error", [False, True])
@pytest.mark.parametrize("json_output", [False, True])
def test_observation_read_failure_prevents_refresh(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    git_error: bool,
    json_output: bool,
) -> None:
    """An unreadable observation remains unavailable even if a retry would work."""
    scenario = stacked_child(tmp_path)
    before = reading(scenario)
    original = stack_store.GitStackRecordReader.read
    reads = 0

    def fail_first(
        reader: stack_store.GitStackRecordReader, branch: str
    ) -> stack_records.RecordResult:
        """Fail the observation and allow subsequent reads to expose a retry."""
        nonlocal reads
        reads += 1
        if reads == 1:
            message = "initial record observation unavailable"
            if git_error:
                error = GitCommandError(["git", "config"], 128, stderr=message)
                with mock.patch.object(Git, "config", side_effect=error, create=True):
                    return original(reader, branch)
            raise stack_record_ports.StackRecordError(message)
        return original(reader, branch)

    with mock.patch.object(stack_store.GitStackRecordReader, "read", fail_first):
        run = run_wheresat_in(
            scenario,
            wheresat.WheresatOptions(
                record=True, expected_old=scenario.boundary, json=json_output
            ),
            capsys,
        )

    assert run.exit_code == Status.INDETERMINATE, run
    diagnostic = (
        "cannot read the stack record for 'child': "
        "stderr: 'initial record observation unavailable'"
        if git_error
        else "initial record observation unavailable"
    )
    reason = (
        "the stack record for child is unusable: "
        f"the record could not be read: {diagnostic}"
    )
    if json_output:
        assert run.envelope["verdict"] == "indeterminate", run
        assert run.envelope["exitCode"] == Status.INDETERMINATE, run
        assert run.envelope["reasons"] == [reason], run
    else:
        require_line(run.stdout, f"  - {reason}")
    assert reads == 1, "the command must preserve the failed observation"
    assert not before.differences(reading(scenario)), (
        "a failed observation writes nothing"
    )


@pytest.mark.parametrize("phase", ["anchor", "rollback"])
def test_rollback_capture_read_failure_preserves_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], phase: str
) -> None:
    """Refuse before writing when validation passes but rollback capture fails."""
    scenario = stacked_child(tmp_path)
    before = reading(scenario)
    original = stack_writes.GitStackRecordWriter._refresh_locked
    capture_attempted = False

    def fail_capture(
        writer: stack_writes.GitStackRecordWriter,
        record: stack_records.StackRecord,
        values: cabc.Mapping[stack_record_git.RecordKey, str],
        *,
        expected_old: str,
    ) -> None:
        """Fail Git's configuration listing after the lock-held comparison."""
        nonlocal capture_attempted
        capture_attempted = True
        error = GitCommandError(
            ["git", "config"], 128, stderr="rollback configuration unavailable"
        )
        with mock.patch.object(Git, "config", side_effect=error, create=True):
            original(writer, record, values, expected_old=expected_old)

    def fail_anchor(
        reader: stack_store.GitStackRecordReader, branch: str
    ) -> str | None:
        """Fail the refresh expectation read before constructing a writer."""
        nonlocal capture_attempted
        capture_attempted = True
        error = GitCommandError(
            ["git", "for-each-ref"], 128, stderr="rollback configuration unavailable"
        )
        with mock.patch.object(Git, "for_each_ref", side_effect=error, create=True):
            return original_anchor(reader, branch)

    original_anchor = stack_store.GitStackRecordReader.anchor
    target, name, replacement = (
        (stack_store.GitStackRecordReader, "anchor", fail_anchor)
        if phase == "anchor"
        else (stack_writes.GitStackRecordWriter, "_refresh_locked", fail_capture)
    )
    with mock.patch.object(target, name, replacement):
        run = run_wheresat_in(
            scenario,
            wheresat.WheresatOptions(
                record=True, json=True, expected_old=scenario.boundary
            ),
            capsys,
        )

    assert capture_attempted, "the validated refresh reached rollback-state capture"
    assert run.exit_code == Status.UNUSABLE, run
    expected = (
        "the anchor for 'child' cannot be read, so it cannot be refreshed: "
        "cannot read the anchor for 'child': "
        "stderr: 'rollback configuration unavailable'"
        if phase == "anchor"
        else "the record for 'child' could not be written: "
        "cannot capture the stack record for 'child': "
        "stderr: 'rollback configuration unavailable'"
    )
    assert run.envelope["error"] == expected, run
    assert not before.differences(reading(scenario)), "no artefact changed"
