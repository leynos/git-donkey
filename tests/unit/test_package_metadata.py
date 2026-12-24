"""Contracts for the package metadata published to PyPI."""

import tomllib
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).parents[2]
REPOSITORY_BLOB_URL = "https://github.com/leynos/git-donkey/blob/main"
EXPECTED_CLASSIFIERS = [
    "Development Status :: 4 - Beta",
    "Environment :: Console",
    "Intended Audience :: Developers",
    "License :: OSI Approved :: ISC License (ISCL)",
    "Operating System :: OS Independent",
    "Programming Language :: Python :: 3",
    "Programming Language :: Python :: 3.13",
    "Topic :: Software Development :: Version Control :: Git",
]
EXPECTED_README_LINKS = [
    '[pypi]: https://img.shields.io/pypi/v/git-donkey "PyPI package"',
    "[package]: https://pypi.org/project/git-donkey/",
    (
        f"[worktree-management skill]: {REPOSITORY_BLOB_URL}"
        "/skill/git-donkey-worktrees/SKILL.md"
    ),
    (
        f"[cleanup checklist]: {REPOSITORY_BLOB_URL}"
        "/skill/git-donkey-worktrees/references/cleanup.md"
    ),
    f"[users' guide]: {REPOSITORY_BLOB_URL}/docs/users-guide.md",
    f"[license]: {REPOSITORY_BLOB_URL}/LICENSE",
    f"[agents.md]: {REPOSITORY_BLOB_URL}/AGENTS.md",
]


def test_pypi_metadata_describes_and_links_the_project() -> None:
    """PyPI metadata should help users find and assess git-donkey."""
    project = tomllib.loads(
        (REPOSITORY_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]

    assert project["description"] == (
        "Git subcommands for branch-based development with linked worktrees"
    ), "PyPI should display a useful one-line package summary"
    assert project["keywords"] == [
        "git",
        "worktree",
        "cli",
        "developer-tools",
    ], "PyPI should expose the package's main search terms"
    assert project["urls"] == {
        "Homepage": "https://df12.studio",
        "Repository": "https://github.com/leynos/git-donkey",
        "Issues": "https://github.com/leynos/git-donkey/issues",
    }, "PyPI should link to the project website and support resources"
    assert project["classifiers"] == EXPECTED_CLASSIFIERS, (
        "PyPI should classify the package for suitable users and environments"
    )


def test_readme_uses_absolute_repository_links_and_pypi_badge() -> None:
    """Published README links should work outside the GitHub repository."""
    readme = (REPOSITORY_ROOT / "README.md").read_text(encoding="utf-8")

    for link_definition in EXPECTED_README_LINKS:
        assert link_definition in readme, (
            f"README should contain the canonical link definition: {link_definition}"
        )
    assert "](skill/" not in readme, "Skill links should work on PyPI"
    assert "](docs/" not in readme, "Documentation links should work on PyPI"
    assert "](LICENSE)" not in readme, "Licence link should work on PyPI"
    assert "](AGENTS.md)" not in readme, "Contribution link should work on PyPI"


def test_users_guide_names_the_manpage_discovery_helper() -> None:
    """The guide should link the helper and give its supported commands."""
    guide = (REPOSITORY_ROOT / "docs/users-guide.md").read_text(encoding="utf-8")
    helper = "https://github.com/leynos/uv-tools-manpage-discover"

    for required in (
        f"\n[uv-tools-manpage-discover]: {helper}\n",
        f"\n[manpage-helper-guide]: {helper}/blob/main/docs/users-guide.md\n",
        f"uv tool install git+{helper}.git\n",
        "\nuv-tools-manpage-discover --dry-run\n",
        "\nuv-tools-manpage-discover\n",
        'man -l "$(uv tool dir)/git-donkey/share/man/man1/git-donkey.1"',
        'man -M "$(uv tool dir)/git-donkey/share/man" git-plonk',
    ):
        assert required in guide, f"users' guide should contain: {required!r}"
    assert "Until that tool is available" not in guide, (
        "users' guide should not say that the helper is unavailable"
    )
