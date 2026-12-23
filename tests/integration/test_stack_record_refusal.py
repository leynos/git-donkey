"""A refused record write, and the birth it leaves behind.

A ``git donkey`` birth writes the branch, the worktree, and the stack record.
The record write can be refused four ways, and each must land as the record
failure it is rather than as a failed worktree — the branch exists, so the run
must say the record is missing and still finish the template overlay that runs
after creation. These cases split from ``test_stack_record_lifecycle``, whose
state machine is about the artefacts a completed run leaves, because a refused
write is the one path that stops before the run completes and is worth reading
on its own.
"""

from __future__ import annotations

import dataclasses
import typing as typ

import pytest
from git import GitCommandError, Repo

from git_donkey import (
    donkey,
    observability,
    slugs,
    stack_record_ports,
    stack_records,
    stack_writes,
    templates,
)
from tests.integration import donkey_helpers
from tests.integration.test_stack_record_lifecycle import _TRUNK
from tests.output_assertions import require_stream, stream

if typ.TYPE_CHECKING:
    from pathlib import Path

    from tests.observability_helpers import RecordingRecorder


def _refuse_writes(monkeypatch: pytest.MonkeyPatch, failure: Exception) -> None:
    """Make every record write raise ``failure``, as a refusing store would.

    The refusal is injected into the store rather than into a writer this test
    builds, so what runs is the whole workflow: the writer the record is handed
    to is the one the command constructed for itself, and the write is the only
    thing replaced. A writer built here would have to be threaded through the
    context the workflow builds for itself, which is what this test did before,
    and it made the test one of those private classes rather than of the
    command.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Patcher the refusal is installed with.
    failure : Exception
        Error every write is to raise, standing for the four ways a write is
        refused: the conflict the store names as its own class, the broader
        error the store reports for any other refusal, the ``ValueError`` its
        ref-path validation raises, and the ``GitCommandError`` a write it does
        not wrap leaves unwrapped.

    """

    def refuse(
        _writer: stack_writes.GitStackRecordWriter,
        _record: stack_records.StackRecord,
    ) -> None:
        """Refuse the record, raising the failure this test configured."""
        raise failure

    monkeypatch.setattr(stack_writes.GitStackRecordWriter, "create", refuse)


def _stack_a_parent(repo: Repo) -> None:
    """Commit to ``parent`` so that a branch cut from it is a stacked branch.

    A branch created at the trunk commit is not stacked, however it is named,
    and is not recorded at all (INV-11), so a parent still at the trunk would
    leave this test with no record write to refuse.
    """
    repo.git.branch("parent", _TRUNK)
    repo.git.checkout("parent")
    donkey_helpers.seed_repo(repo, "parent.txt", "parent work")
    repo.git.checkout(_TRUNK)


@dataclasses.dataclass(frozen=True, slots=True)
class _Refusal:
    """One of the four ways a record write is refused, and how it is recorded.

    Parameters
    ----------
    failure : Exception
        Error every write raises, standing for one way a store refuses.
    kind : observability.ErrorKind | None
        The kind the run records the refusal as, or ``None`` where the
        vocabulary has no kind for the failure.

    """

    failure: Exception
    kind: observability.ErrorKind | None


_REFUSALS: typ.Final = (
    _Refusal(
        failure=stack_record_ports.StackRecordConflictError(
            "the branch already has a record"
        ),
        kind="stack_record_conflict",
    ),
    _Refusal(
        failure=stack_record_ports.StackRecordError("the store refused the record"),
        kind=None,
    ),
    _Refusal(
        failure=ValueError("the branch name is not a ref path component"),
        kind="stack_record_malformed",
    ),
    _Refusal(
        failure=GitCommandError("git", 128, stderr=b"fatal: unable to write ref"),
        kind="git_command_error",
    ),
)
"""The four refusals, in the order the cases are named."""


@dataclasses.dataclass(frozen=True, slots=True)
class _RefusedBirth:
    """A clone whose record writes are refused, and the refusal that refuses them.

    Parameters
    ----------
    scenario : donkey_helpers.DonkeyScenario
        The clone the command is run in, with its parent branch already stacked.
    refusal : _Refusal
        The failure this case injects, and the kind it is recorded as.

    """

    scenario: donkey_helpers.DonkeyScenario
    refusal: _Refusal


def _refusal_stderr_lines(scenario: donkey_helpers.DonkeyScenario) -> tuple[str, ...]:
    """Return the progress lines the command prints before it refuses a record."""
    return (
        "Using remote: origin",
        f"Creating new branch '{scenario.branch}' from 'parent' in a new worktree",
    )


def _refusal_diagnostic(failure: Exception) -> str:
    """Return the refusal diagnostic, which carries ``failure``'s own text.

    The text is taken from the exception this suite constructs rather than
    restated, so a ``GitCommandError``'s multi-line GitPython rendering is
    pinned exactly without this module depending on its wording.

    Parameters
    ----------
    failure : Exception
        The error every record write raised.

    Returns
    -------
    str
        The diagnostic, without its newline.

    """
    return (
        "git-donkey: 💀 the branch was created but its stack record was not "
        f"written: {failure}"
    )


def _refusal_stderr(
    scenario: donkey_helpers.DonkeyScenario,
    failure: Exception,
    *,
    template_dir: Path | None = None,
) -> str:
    """Return the complete error stream a refused record write must produce.

    Parameters
    ----------
    scenario : donkey_helpers.DonkeyScenario
        The clone the run was made in, which names the branch and its base.
    failure : Exception
        The error every record write raised.
    template_dir : Path | None, optional
        Template directory the run reported it applied. A run that applies the
        overlay reports it after the refusal, because the worktree the refusal
        left on disk is the one it sets up.

    Returns
    -------
    str
        The whole expected stream, ending with its final newline.

    """
    lines = [*_refusal_stderr_lines(scenario), _refusal_diagnostic(failure)]
    if template_dir is not None:
        lines.append(f"Applying template overlay from: {template_dir}")
    return stream(*lines)


@pytest.fixture
def refused_birth(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> _RefusedBirth:
    """Return a clone whose record writes raise the case's failure.

    The refusal is installed into the store rather than into a writer this test
    builds, so what runs is the whole command: the writer the record is handed
    to is the one ``git donkey`` constructed for itself. The case comes from the
    test's own parametrization, so the four refusals stay four named cases
    rather than becoming a loop inside one test.

    Parameters
    ----------
    tmp_path : Path
        Directory the clone and its bare remote are created under.
    monkeypatch : pytest.MonkeyPatch
        Patcher the working directory and the refusal are installed with.
    request : pytest.FixtureRequest
        The parametrized case this fixture was asked for.

    Returns
    -------
    _RefusedBirth
        The clone, with a stacked parent and the refusal installed.

    """
    refusal = typ.cast("_Refusal", request.param)
    scenario = donkey_helpers.new_scenario(tmp_path, monkeypatch, "child")
    _stack_a_parent(scenario.repo)
    _refuse_writes(monkeypatch, refusal.failure)
    return _RefusedBirth(scenario=scenario, refusal=refusal)


@pytest.mark.parametrize(
    "refused_birth",
    _REFUSALS,
    ids=["conflict", "store-error", "value-error", "git-error"],
    indirect=True,
)
def test_a_refused_record_write_is_reported_as_a_failed_record(
    capsys: pytest.CaptureFixture[str],
    recording_recorder: RecordingRecorder,
    refused_birth: _RefusedBirth,
) -> None:
    """A record refused after the branch exists is not reported as a bad birth.

    The write is refused four ways: with the conflict the store names as its own
    class, with the store's base error, with the ``ValueError`` its ref-path
    validation raises, and with the ``GitCommandError`` a write it does not wrap
    leaves unwrapped. All four leave the branch created and the record unwritten,
    so all four are reported as a birth whose record could not be written rather
    than as a worktree that could not be added — and all four are recorded, so
    the write step says how it ended rather than stopping at ``started``.
    """
    scenario = refused_birth.scenario
    failure = refused_birth.refusal.failure
    expected_kind = refused_birth.refusal.kind

    with pytest.raises(SystemExit) as excinfo:
        donkey.run_git_donkey(scenario.branch, "parent", no_pull=True)

    stderr = capsys.readouterr().err
    assert excinfo.value.code == 1, "a record that cannot be written is an error"
    require_stream(
        stderr,
        _refusal_stderr(scenario, failure),
        context="git donkey stderr",
    )
    assert scenario.branch in scenario.repo.heads, (
        "the message is true: the branch really was created"
    )
    assert recording_recorder.outcomes("stack_record_write") == [
        "started",
        "failure",
    ], "the refused write is recorded as a failure, not left in its started state"
    recorded = recording_recorder.error_kinds("stack_record_write")
    assert recorded == ([] if expected_kind is None else [expected_kind]), (
        f"the refusal is recorded as {expected_kind}, got: {recorded}"
    )
    assert recording_recorder.outcomes("worktree_creation") == [
        "started",
        "success",
    ], (
        "a refusal of the record is not a failed creation: the worktree the "
        "branch was created in is there, and only the record is missing"
    )


@pytest.mark.parametrize(
    "refused_birth",
    _REFUSALS,
    ids=["conflict", "store-error", "value-error", "git-error"],
    indirect=True,
)
def test_a_refused_record_write_still_applies_the_template_overlay(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    refused_birth: _RefusedBirth,
) -> None:
    """The overlay runs even though the record write failed and the run stops.

    A refused record leaves the worktree on disk, so a run that returned before
    the overlay would leave it half set up; retrying the same command would then
    fail because the branch is already checked out. The record diagnostic and
    the failure status are kept, and the overlay is applied first, exactly as it
    is on a run whose record was written.
    """
    scenario = refused_birth.scenario
    template_base = tmp_path / "templates"
    template_dir = template_base / slugs.slug_dash_adler32(
        scenario.remote_path.as_posix()
    )
    template_dir.mkdir(parents=True)
    (template_dir / ".editorconfig").write_text("[*]\nindent_size = 2\n")
    monkeypatch.setattr(templates, "_get_template_base_dir", lambda: template_base)

    with pytest.raises(SystemExit) as excinfo:
        donkey.run_git_donkey(scenario.branch, "parent", no_pull=True)

    assert excinfo.value.code == 1, "the record refusal is still a failure"
    require_stream(
        capsys.readouterr().err,
        _refusal_stderr(
            scenario,
            refused_birth.refusal.failure,
            template_dir=template_dir,
        ),
        context="git donkey stderr",
    )
    worktree = scenario.local_path.parent / f"{scenario.local_path.name}.worktrees"
    assert (worktree / scenario.branch / ".editorconfig").is_file(), (
        "the template overlay was applied to the worktree that was created"
    )


@pytest.mark.parametrize("complete", [False, True])
def test_create_error_output_renders_explicit_restoration_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    complete: bool,
) -> None:
    """Create keeps rollback guidance after removing domain-side formatting."""
    scenario = donkey_helpers.new_scenario(tmp_path, monkeypatch, "child")
    _stack_a_parent(scenario.repo)
    failure = stack_record_ports.StackRecordError("primary create failure")
    original_cause = ValueError("original create cause")
    failure.__cause__ = original_cause
    failure.restoration_complete = complete
    _refuse_writes(monkeypatch, failure)
    with pytest.raises(SystemExit) as caught:
        donkey.run_git_donkey(scenario.branch, "parent", no_pull=True)
    stderr = capsys.readouterr().err
    assert "primary create failure" in stderr, (
        "the primary failure reaches the operator"
    )
    assert ("Rollback incomplete" in stderr) is (not complete), (
        "create renders guidance only for incomplete repair"
    )
    assert caught.value.__cause__ is failure, "the command retains the original error"
    assert failure.args == ("primary create failure",), "the original arguments survive"
    assert failure.__cause__ is original_cause, "the original cause survives"
