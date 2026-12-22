"""Command coverage for restoration and exact reapplication."""

from __future__ import annotations

import dataclasses

import pytest
from git import Repo
from pytest_bdd import given, parsers, scenarios

from tests import git_repo_helpers
from tests.integration.test_git_wheresat_bdd import WheresatJourney, _replaced

pytestmark = [pytest.mark.timeout(120), pytest.mark.usefixtures("_fixed_commit_dates")]

pytest_plugins = ["tests.integration.test_git_wheresat_bdd"]
scenarios("features/git_wheresat_restoration.feature")


@given(parsers.parse("the child {operation}"))
def child_changes_inherited_content(scenario: WheresatJourney, operation: str) -> None:
    """Change the inherited parent path before asking the actual command to replay."""
    journey = scenario.journey
    with journey.scenario.repo() as repo:
        inherited = repo.commit(journey.inherited_head)
        changed = inherited.diff(inherited.parents[0])
        path = changed[0].a_path
        assert path is not None, "the parent must change a path"
        original = (inherited.tree / path).data_stream.read().decode()
    with Repo(journey.directory) as child:
        child.git.reset("--hard", journey.inherited_head)
        target = journey.directory / path
        if operation == "repeats the original landed addition":
            child.git.rm(path)
            child.git.commit("-m", "Delete inherited path")
        else:
            assert operation == "restores a temporary edit to inherited content", (
                operation
            )
            git_repo_helpers.commit_file(
                child, target, "temporary child edit", "Temporary edit"
            )
        git_repo_helpers.commit_file(child, target, original, "Restore inherited path")
        tip = git_repo_helpers.commit_file(
            child, journey.directory / "extra-child.txt", "child", "Later child work"
        )
    _replaced(
        scenario,
        dataclasses.replace(
            journey, scenario=dataclasses.replace(journey.scenario, tip=tip)
        ),
    )
