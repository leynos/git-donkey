"""Check with ``uv`` that the project lock covers the build tools.

Dependabot can only update a build tool that has an entry in ``uv.lock``. The
unit tests compare the declarations; these tests check the lock itself.
"""

from __future__ import annotations

import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import] - runs the declared lock tool.
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

_ROOT = Path(__file__).resolve().parents[2]


def test_uv_accepts_the_committed_lock(tmp_path: Path) -> None:
    """``uv`` finds the lock current without network access or stored metadata."""
    uv = shutil.which("uv")
    assert uv is not None, "the lock test requires uv"
    for name in ("pyproject.toml", "uv.lock"):
        shutil.copy(_ROOT / name, tmp_path)

    completed = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed argv
        [uv, "lock", "--check", "--offline", "--cache-dir", str(tmp_path / "cache")],
        cwd=tmp_path,
        capture_output=True,
        check=False,
        text=True,
    )

    # A stale lock makes uv resolve again, so offline it reports a failed fetch.
    assert completed.returncode == 0, (
        f"uv.lock may not match pyproject.toml; run `uv lock`\n{completed.stderr}"
    )


def test_every_build_requirement_has_a_locked_package() -> None:
    """Each declared build tool has a package entry for Dependabot to update."""
    project = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    lock = tomllib.loads((_ROOT / "uv.lock").read_text(encoding="utf-8"))
    required = {
        canonicalize_name(Requirement(entry).name)
        for entry in project["build-system"]["requires"]
    }
    missing = required - {package["name"] for package in lock["package"]}
    assert not missing, f"uv.lock has no package entry for {sorted(missing)}"
