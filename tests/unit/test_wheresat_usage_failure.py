"""The bounded observation a refused ``git wheresat`` run records.

A run that cannot start — an unresolved branch, a malformed ``--parent``, a
write the anchor refused — has no assessment to record, but it is still a run a
consumer watching the recorder needs to see. The observation carries the
bounded class of the refusal and the ``error`` verdict, and never the message,
the branch name, a path, or a URL: those belong in the envelope or on standard
error, where a person reads them, not in an aggregatable record.
"""

from __future__ import annotations

import json
import typing as typ
from pathlib import Path

import pytest

from git_donkey import (
    observability,
    wheresat,
    wheresat_graph,
    wheresat_output,
    wheresat_run_policy,
)
from git_donkey.wheresat_errors import (
    DetachedHeadError,
    InvalidBranchNameError,
    InvalidRemoteNameError,
    NoRemoteError,
    ParentSyntaxError,
    WheresatRequestError,
)
from tests import git_repo_helpers

if typ.TYPE_CHECKING:
    from git import Repo

    from tests.observability_helpers import RecordingRecorder

_ABSENT_BRANCH = "no-such-branch"


def _recorded(repo: Repo, options: wheresat.WheresatOptions) -> int:
    """Run ``git wheresat`` against ``repo`` and return its exit status."""
    return wheresat.run_git_wheresat(
        options,
        dependencies=wheresat.WheresatDependencies(
            repo=repo, graph=wheresat_graph.GitWheresatGraph(repo)
        ),
    )


def test_a_refused_run_records_one_bounded_error_observation(
    tmp_path: Path,
    recording_recorder: RecordingRecorder,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An unresolved branch is recorded as one failure with the error verdict."""
    with git_repo_helpers.seed_repo(tmp_path / "repo") as repo:
        options = wheresat.WheresatOptions(
            branch=_ABSENT_BRANCH, onto="main", json=True, offline=True
        )

        exit_code = _recorded(repo, options)

        assert exit_code == wheresat_run_policy.EXIT_USAGE, (
            "a branch that does not resolve is a usage failure"
        )
        observations = list(recording_recorder.observations)
        assert len(observations) == 1, (
            f"a refused run records one observation, got {observations}"
        )
        observation = observations[0]
        assert observation.operation == "boundary_assessment", (
            "the refusal is recorded under the assessment operation"
        )
        assert observation.outcome == "failure", "the refusal is a failure outcome"
        assert observation.verdict == wheresat_run_policy.ERROR_VERDICT, (
            "the observation carries the same error verdict the envelope prints"
        )
        assert observation.error_kind == "usage_refusal", (
            "the refusal is labelled with the bounded usage class"
        )
        assert not observation.attributes().keys() - {
            "operation",
            "outcome",
            "verdict",
            "error_kind",
        }, f"no other label is set on a refusal, got {observation.attributes()}"
        assert not recording_recorder.leaked_details((
            _ABSENT_BRANCH,
            str(repo.working_tree_dir),
            "cannot resolve",
        )), "no branch, path, or message text reaches the record"
        payload = json.loads(capsys.readouterr().out)
        assert payload["verdict"] == observation.verdict, (
            "the envelope and the observation report one verdict word"
        )
        assert _ABSENT_BRANCH in payload["error"], (
            "the message the person reads still names the branch that did not resolve"
        )


def test_a_refusal_kind_is_declared_bounded() -> None:
    """The kind a refusal records is in the declared vocabulary, not ad hoc."""
    assert "usage_refusal" in typ.get_args(observability.ErrorKind.__value__), (
        "the kind a refused run records is part of the declared ErrorKind set"
    )


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        pytest.param(
            DetachedHeadError(),
            "name one with --branch",
            id="detached-head",
        ),
        pytest.param(
            InvalidBranchNameError("bad?name", "it contains '?'"),
            "--branch cannot name a branch: it contains '?'",
            id="invalid-branch",
        ),
        pytest.param(
            InvalidRemoteNameError("bad?name", "it contains '?'"),
            "--remote cannot name a remote: it contains '?'",
            id="invalid-remote",
        ),
        pytest.param(
            NoRemoteError(),
            "pass --onto to name the replay target",
            id="no-remote",
        ),
        pytest.param(
            ParentSyntaxError("not-a-parent"),
            "--parent must be OWNER/REPOSITORY#NUMBER, not 'not-a-parent'",
            id="parent-syntax",
        ),
    ],
)
def test_request_errors_render_their_operator_wording(
    error: WheresatRequestError,
    expected: str,
) -> None:
    """Request-error wording is produced by the output unit, not the command."""
    assert expected in wheresat_output.usage_failure_text(error), (
        "the rendered output names the option an operator must change"
    )


def test_an_invalid_remote_is_a_usage_failure_in_text_and_json(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An unsafe remote name is reported as a usage failure in both modes."""
    bad_remote = "bad?name"
    with git_repo_helpers.seed_repo(tmp_path / "repo") as repo:
        json_code = _recorded(
            repo, wheresat.WheresatOptions(remote=bad_remote, json=True, offline=True)
        )
        json_output = capsys.readouterr()
        text_code = _recorded(
            repo, wheresat.WheresatOptions(remote=bad_remote, json=False, offline=True)
        )
        text_output = capsys.readouterr()

    assert json_code == wheresat_run_policy.EXIT_USAGE, (
        "an invalid remote is a usage failure, not an uncaught traceback"
    )
    assert not json_output.err, "the JSON mode writes only its envelope"
    payload = json.loads(json_output.out)
    assert payload["exitCode"] == wheresat_run_policy.EXIT_USAGE, (
        "the error envelope carries the usage status"
    )
    assert "--remote" in payload["error"], "the envelope names the option it refused"
    assert bad_remote in payload["error"], "the envelope names the value it refused"
    assert text_code == wheresat_run_policy.EXIT_USAGE, (
        "the text mode reports the same usage failure"
    )
    assert not text_output.out, "the text mode writes no envelope"
    assert "--remote" in text_output.err, "the diagnostic names the option it refused"
    assert bad_remote in text_output.err, "the diagnostic names the value it refused"


def test_an_unparsable_configuration_is_a_usage_failure(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An unreadable repository configuration is an explicit fault, not a traceback."""
    with git_repo_helpers.seed_repo(tmp_path / "repo") as repo:
        config_path = Path(repo.git_dir) / "config"
        config_path.write_text("this line has no section header\n", encoding="utf-8")

        exit_code = _recorded(repo, wheresat.WheresatOptions(json=True, offline=True))
        captured = capsys.readouterr()

    assert exit_code == wheresat_run_policy.EXIT_USAGE, (
        "an unreadable configuration is a usage failure rather than an escape"
    )
    assert not captured.err, "the JSON mode writes only its envelope"
    payload = json.loads(captured.out)
    assert "repository configuration could not be read" in payload["error"], (
        "the envelope names the configuration fault"
    )
