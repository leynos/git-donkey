"""Exercise manpage generation, wheel installation, and sdist rebuilding.

Build both distributions from checkout inputs and from the source archive with
offline ``uv build`` calls, then install and uninstall the wheel to check page
placement. A session fixture prepares uv's build-backend cache: it probes a
minimal project that declares the repository's exact ``[build-system]``
requirements, performs one online build only for a recognised cache miss, and
keeps every other failure's diagnostic. A file lock serialises that warm-up
across pytest-xdist workers. The measured builds stay offline, so they prove a
distribution build needs no network. ``make test`` runs this module after its
``make build`` prerequisite, the cache lives in ``.uv-cache``, and
``docs/manpages-design.md`` records the design.
"""

from __future__ import annotations

import base64
import csv
import dataclasses
import hashlib
import inspect
import io
import shutil
import sys
import tarfile
import tomllib
import typing as typ
import zipfile
from email import policy
from email.parser import BytesParser
from pathlib import Path, PurePosixPath

import pytest

from tests.integration.manpage_backend_cache import (
    CommandResult,
    environment,
    run_measured_build,
    warm_backend_cache,
)

if typ.TYPE_CHECKING:
    from email.message import Message

_ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.timeout(180)


@dataclasses.dataclass(frozen=True, slots=True)
class DistributionBuild:
    """Keep built distributions and their isolated test environment together.

    Attributes
    ----------
    root : Path
        Temporary build workspace.
    wheel : Path
        Wheel built directly from the source tree.
    sdist : Path
        Source distribution containing the manual sources.
    rebuilt_wheel : Path
        Wheel rebuilt independently from the source distribution.
    environment : dict[str, str]
        Environment with isolated user data and tool directories.

    """

    root: Path
    wheel: Path
    sdist: Path
    rebuilt_wheel: Path
    environment: dict[str, str]


def _commands() -> tuple[str, ...]:
    """Read the installed command names rather than duplicate their inventory."""
    config = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return tuple(config["project"]["scripts"])


def _copy_sources(destination: Path) -> Path:
    """Copy only build inputs, without Git metadata or pre-generated pages."""
    destination.mkdir()
    for name in ("pyproject.toml", "README.md", "LICENSE"):
        shutil.copy2(_ROOT / name, destination / name)
    for name in ("git_donkey", "docs/man"):
        shutil.copytree(
            _ROOT / name,
            destination / name,
            ignore=shutil.ignore_patterns("__pycache__", "*.1"),
        )
    return destination


def _venv_python(environment: Path) -> Path:
    """Return the interpreter inside an isolated installation environment."""
    return environment / "bin/python"


def _assert_success(result: CommandResult) -> None:
    """Include build diagnostics in a failed test rather than hide stderr."""
    assert result.returncode == 0, result.output


def _manuals(wheel: Path) -> dict[str, bytes]:
    """Read every manpage from its installed-data location in a wheel."""
    with zipfile.ZipFile(wheel) as archive:
        return {
            PurePosixPath(name).name: archive.read(name)
            for name in archive.namelist()
            if ".data/data/share/man/man1/" in name
        }


def _package_metadata(wheel: Path) -> Message:
    """Read the core metadata embedded in a built wheel."""
    with zipfile.ZipFile(wheel) as archive:
        metadata_paths = [
            name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
        ]
        assert len(metadata_paths) == 1, (
            f"wheel must contain one METADATA file: {metadata_paths}"
        )
        return BytesParser(policy=policy.default).parsebytes(
            archive.read(metadata_paths[0])
        )


@pytest.fixture(scope="session")
def build_backends(tmp_path_factory: pytest.TempPathFactory) -> None:
    """Make the build backends resolvable by the module's offline builds.

    A fresh checkout starts with an empty ``.uv-cache``, so its offline builds
    cannot resolve ``hatchling``, ``hatch-build-scripts`` or ``docutils`` and
    every test in this module fails for a reason unrelated to the code under
    test. Prove the cache satisfies them before the measured builds run, and
    warm it with one online build only when it cannot. The measured builds stay
    offline, so they still prove that building a distribution needs no network.
    """
    root = tmp_path_factory.mktemp("manpage-backends")
    warm_backend_cache(
        root,
        environment(root, _ROOT / ".uv-cache"),
        _ROOT / "pyproject.toml",
    )


@pytest.fixture(scope="module")
def distributions(
    tmp_path_factory: pytest.TempPathFactory,
    build_backends: None,
) -> DistributionBuild:
    """Build from checkout inputs and then independently from the sdist.

    Returns
    -------
    DistributionBuild
        Both wheels, the sdist, and an isolated installation environment.

    """
    root = tmp_path_factory.mktemp("manpage-packaging")
    source = _copy_sources(root / "source")
    build_environment = environment(root, _ROOT / ".uv-cache")
    # Stale outputs must never hide a broken or omitted generation command.
    for command in _commands():
        (source / f"docs/man/{command}.1").write_text("stale manual", encoding="utf-8")
    _assert_success(
        run_measured_build(
            ("build", "--python", sys.executable, "--sdist", "--wheel"),
            source,
            build_environment,
        )
    )
    (wheel,) = (source / "dist").glob("*.whl")
    (sdist,) = (source / "dist").glob("*.tar.gz")
    _assert_success(
        run_measured_build(
            (
                "build",
                "--python",
                sys.executable,
                "--wheel",
                str(sdist),
                "--out-dir",
                str(root / "rebuilt"),
            ),
            root,
            build_environment,
        )
    )
    (rebuilt_wheel,) = (root / "rebuilt").glob("*.whl")
    return DistributionBuild(root, wheel, sdist, rebuilt_wheel, build_environment)


def test_packaging_tests_request_the_cache_fixture() -> None:
    """The measured builds and the broken-source test depend on the warm-up."""
    for name, subject in (
        ("distributions", distributions),
        (
            "test_broken_manual_source_fails_the_build",
            test_broken_manual_source_fails_the_build,
        ),
    ):
        parameters = inspect.signature(subject).parameters
        assert "build_backends" in parameters, (
            f"{name} must request the cache warm-up fixture"
        )


def test_build_backends_warms_the_repository_cache(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The session fixture warms the repository cache from its pyproject."""
    recorded_environment: dict[str, str] = {}
    recorded_pyproject: Path | None = None

    def warm(
        work: Path,
        environment: dict[str, str],
        pyproject: Path,
        *,
        tools: object = None,
    ) -> None:
        """Record what the fixture asks the warm-up to use."""
        nonlocal recorded_environment, recorded_pyproject
        recorded_environment = environment
        recorded_pyproject = pyproject

    monkeypatch.setattr(sys.modules[__name__], "warm_backend_cache", warm)
    inspect.unwrap(build_backends)(tmp_path_factory)
    assert recorded_environment["UV_CACHE_DIR"] == str(_ROOT / ".uv-cache"), (
        "the warm-up must target the repository cache"
    )
    assert recorded_pyproject == _ROOT / "pyproject.toml", (
        "the warm-up must read the repository pyproject"
    )


def test_distributions_uses_the_repository_cache(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The measured builds use the same repository cache as the warm-up."""
    seen: list[dict[str, str]] = []

    def fake_run(
        arguments: tuple[str, ...],
        cwd: Path,
        environment: dict[str, str],
    ) -> CommandResult:
        """Record the environment and create the expected build outputs."""
        seen.append(environment)
        if "--out-dir" in arguments:
            out_dir = Path(arguments[arguments.index("--out-dir") + 1])
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "git_donkey-0.0.0-py3-none-any.whl").write_bytes(b"")
        else:
            dist = cwd / "dist"
            dist.mkdir(parents=True, exist_ok=True)
            (dist / "git_donkey-0.0.0-py3-none-any.whl").write_bytes(b"")
            (dist / "git_donkey-0.0.0.tar.gz").write_bytes(b"")
        return CommandResult(0, "", "")

    monkeypatch.setattr(sys.modules[__name__], "run_measured_build", fake_run)
    inspect.unwrap(distributions)(tmp_path_factory, None)
    assert seen, "the measured builds must run"
    assert all(item["UV_CACHE_DIR"] == str(_ROOT / ".uv-cache") for item in seen), (
        "measured builds must use the repository cache"
    )


def test_wheel_contains_complete_recorded_manpages(
    distributions: DistributionBuild,
) -> None:
    """Ship real roff pages, with hashes in RECORD and no misplaced copies."""
    manuals = _manuals(distributions.wheel)
    assert set(manuals) == {f"{command}.1" for command in _commands()}, (
        f"wheel must ship one page per installed command: {sorted(manuals)}"
    )
    for name, content in manuals.items():
        assert b".TH " in content, f"{name} must open with a roff title"
        assert b".SH SYNOPSIS" in content, f"{name} must carry a synopsis section"
        assert b".SH DESCRIPTION" in content, f"{name} must carry a description"
        assert b"stale manual" not in content, f"generation left {name} stale"
        assert b"\x1b" not in content, f"{name} must not carry terminal escapes"
    with zipfile.ZipFile(distributions.wheel) as archive:
        (record,) = (name for name in archive.namelist() if name.endswith("/RECORD"))
        records = {
            row[0]: row[1:]
            for row in csv.reader(io.StringIO(archive.read(record).decode()))
        }
        pages = [name for name in archive.namelist() if name.endswith(".1")]
        assert len(pages) == len(manuals), "wheel must carry one copy of each page"
        for name in pages:
            assert ".data/data/share/man/man1/" in name, (
                f"{name} is outside the wheel data scheme"
            )
            content = archive.read(name)
            digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest())
            assert records[name] == [
                "sha256=" + digest.rstrip(b"=").decode(),
                str(len(content)),
            ], f"RECORD must hash the installed bytes of {name}"


def test_every_page_is_titled_and_named(distributions: DistributionBuild) -> None:
    """A page's title line and NAME section identify it, from either build."""
    for wheel in (distributions.wheel, distributions.rebuilt_wheel):
        manuals = _manuals(wheel)
        for command in _commands():
            lines = manuals[f"{command}.1"].decode().splitlines()
            titles = [line for line in lines if line.startswith(".TH ")]
            assert titles == [f'.TH "{command}" "1" "" "" "Git-donkey manual"'], (
                f"{wheel.name}: {command} must give its name, section and manual"
            )
            # Docutils spells the heading "Name", which man-db accepts.
            name = lines[lines.index(".SH Name") + 1]
            assert name.startswith(f"{command} \\- "), (
                f"{wheel.name}: {command} must name itself, not {name!r}"
            )


def test_wheels_publish_project_metadata(distributions: DistributionBuild) -> None:
    """Publish complete PyPI metadata from source and rebuilt distributions."""
    expected_project_urls = [
        "Homepage, https://df12.studio",
        "Repository, https://github.com/leynos/git-donkey",
        "Issues, https://github.com/leynos/git-donkey/issues",
    ]
    expected_classifiers = [
        "Development Status :: 4 - Beta",
        "Environment :: Console",
        "Intended Audience :: Developers",
        "License :: OSI Approved :: ISC License (ISCL)",
        "Operating System :: OS Independent",
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3.13",
        "Topic :: Software Development :: Version Control :: Git",
    ]
    expected_readme_links = [
        '[pypi]: https://img.shields.io/pypi/v/git-donkey "PyPI package"',
        "[package]: https://pypi.org/project/git-donkey/",
        "https://github.com/leynos/git-donkey/blob/main/skill/git-donkey-worktrees/SKILL.md",
        "https://github.com/leynos/git-donkey/blob/main/skill/git-donkey-worktrees/references/cleanup.md",
        "https://github.com/leynos/git-donkey/blob/main/docs/users-guide.md",
        "https://github.com/leynos/git-donkey/blob/main/LICENSE",
        "https://github.com/leynos/git-donkey/blob/main/AGENTS.md",
    ]

    for wheel in (distributions.wheel, distributions.rebuilt_wheel):
        metadata = _package_metadata(wheel)
        assert metadata["Summary"] == (
            "Git subcommands for branch-based development with linked worktrees"
        ), f"{wheel.name} should publish the package summary"
        assert metadata["Keywords"] == "cli,developer-tools,git,worktree", (
            f"{wheel.name} should publish the search keywords"
        )
        assert metadata.get_all("Project-URL") == expected_project_urls, (
            f"{wheel.name} should publish the project URLs"
        )
        assert metadata.get_all("Classifier") == expected_classifiers, (
            f"{wheel.name} should publish the classifiers"
        )
        readme = metadata.get_payload()
        assert isinstance(readme, str), f"{wheel.name} README should be text"
        for expected_link in expected_readme_links:
            assert expected_link in readme, (
                f"{wheel.name} README should publish {expected_link}"
            )


def test_sdist_contains_sources_not_generated_pages(
    distributions: DistributionBuild,
) -> None:
    """Require a self-contained sdist without stale generated manpages."""
    with tarfile.open(distributions.sdist) as archive:
        paths = {
            PurePosixPath(*PurePosixPath(name).parts[1:]).as_posix()
            for name in archive.getnames()
        }
    assert "docs/man/docutils.conf" in paths, "sdist must carry the generator config"
    assert {f"docs/man/{command}.rst" for command in _commands()} <= paths, (
        "sdist must carry every manual source"
    )
    assert not any(path.endswith(".1") for path in paths), (
        "sdist must not ship generated pages"
    )
    assert _manuals(distributions.rebuilt_wheel) == _manuals(distributions.wheel), (
        "rebuilding from the sdist must reproduce the pages byte for byte"
    )


def test_install_places_and_removes_environment_manpages(
    distributions: DistributionBuild,
) -> None:
    """Install without promoting files into the user manpath."""
    environment = distributions.root / "environment"
    _assert_success(
        run_measured_build(
            ("venv", "--python", sys.executable, str(environment)),
            distributions.root,
            distributions.environment,
        )
    )
    interpreter = _venv_python(environment)
    # Page placement does not depend on the runtime dependency graph, and that
    # graph cannot be resolved offline: loctocat requires halo, whose only
    # published wheel targets Python 2.
    _assert_success(
        run_measured_build(
            (
                "pip",
                "install",
                "--no-deps",
                "--python",
                str(interpreter),
                str(distributions.wheel),
            ),
            distributions.root,
            distributions.environment,
        )
    )
    installed = environment / "share/man/man1"
    assert {path.name: path.read_bytes() for path in installed.glob("*.1")} == _manuals(
        distributions.wheel
    ), "installed pages must match the wheel contents"
    assert not (distributions.root / "xdg-data/man").exists(), (
        "installing must not populate the user manpath"
    )
    _assert_success(
        run_measured_build(
            ("pip", "uninstall", "--python", str(interpreter), "git-donkey"),
            distributions.root,
            distributions.environment,
        )
    )
    assert not list(installed.glob("*.1")), "uninstall must remove the pages"
    assert not (distributions.root / "xdg-data/man").exists(), (
        "uninstall must leave the user manpath untouched"
    )


@pytest.mark.parametrize("failure", ["missing", "malformed"])
def test_broken_manual_source_fails_the_build(
    tmp_path: Path,
    failure: str,
    build_backends: None,
) -> None:
    """Refuse missing or malformed sources instead of shipping stale pages."""
    source = _copy_sources(tmp_path / "source")
    manual = source / "docs/man/git-donkey.rst"
    (source / "docs/man/git-donkey.1").write_text("stale manual", encoding="utf-8")
    if failure == "missing":
        manual.unlink()
    else:
        with manual.open("a", encoding="utf-8") as stream:
            stream.write("\n.. nonexistent-manpage-directive::\n")
    result = run_measured_build(
        ("build", "--python", sys.executable, "--wheel"),
        source,
        environment(tmp_path, _ROOT / ".uv-cache"),
    )
    assert result.returncode != 0, f"a {failure} source must fail the build"
    assert "git-donkey.rst" in result.output, "build must name the offending source"
    assert not list((source / "dist").glob("*.whl")), (
        "a failed build must not publish a wheel"
    )
