"""Check the inputs to Dependabot's uv updater.

The updater rewrites normalized names case-sensitively and treats discovered
requirements files as inputs to the project lock. Release builds have their
own hash-pinned environment.
"""

import tomllib
from pathlib import Path, PurePosixPath

from packaging.requirements import Requirement

from tests.release_contract import document

_ROOT = Path(__file__).resolve().parents[2]


def test_uv_can_match_declared_names() -> None:
    """The updater accepts punctuation variants but requires lower-case names."""
    project = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    groups = project["dependency-groups"]
    requirements = [
        *project["project"]["dependencies"],
        *project["build-system"]["requires"],
        *(
            entry
            for group in groups.values()
            for entry in group
            if isinstance(entry, str)
        ),
    ]
    names = {Requirement(entry).name for entry in requirements}
    unmatched = {name for name in names if name != name.lower()}
    assert not unmatched, f"Dependabot cannot rewrite these names: {unmatched}"


def test_uv_separates_release_pins_from_project_lock() -> None:
    """Keep the live manifest and lock visible without mixing in release pins."""
    config = document(_ROOT / ".github/dependabot.yml")
    (update,) = [
        job
        for job in config["updates"]
        if job["package-ecosystem"] == "uv" and job["directory"] == "/"
    ]
    paths = {"pyproject.toml", "uv.lock", "build-constraints.txt"}
    visible = {
        path
        for path in paths
        if not any(
            PurePosixPath(path).full_match(pattern)
            for pattern in update.get("exclude-paths", [])
        )
    }
    assert visible == {"pyproject.toml", "uv.lock"}, (
        "Separate the two build environments"
    )


def test_build_group_matches_the_build_requirements() -> None:
    """The group and build system must declare the same requirements."""
    project = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    required = {Requirement(entry) for entry in project["build-system"]["requires"]}
    group = project["dependency-groups"].get("build", [])
    locked = {Requirement(entry) for entry in group}
    assert locked == required, f"Build requirements differ: {locked ^ required}"
