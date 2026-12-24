r"""Run the mount check that the retirement procedure tells operators to use.

Mounts cannot be created in the test environment, so ``findmnt`` is replaced by
a function that prints sample raw output, in which it escapes spaces and
backslashes as ``\x20`` and ``\x5c``. The tests pin what the commands print:
the mounts inside the task, a positive go-ahead when there are none, and no
go-ahead when the listing cannot be trusted.
"""

import re
import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import] - runs the documented commands.
import textwrap
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_BASH = shutil.which("bash")
_DOCUMENTS = ("docs/users-guide.md", "docs/man/git-scratch.rst")
_CLEAR = "no mounts remain"


def _snippet(document: str) -> str:
    """Return the documented commands that list mounts inside a task."""
    text = (_ROOT / document).read_text(encoding="utf-8")
    pattern = r"^( *)if dir=\$\(realpath.*?^\1fi$"
    match = re.search(pattern, text, re.MULTILINE | re.DOTALL)
    assert match, f"{document} must list mounts with findmnt"
    return textwrap.dedent(match.group(0))


def _run(
    document: str, task: str, findmnt: str, **env: str
) -> subprocess.CompletedProcess[str]:
    """Run the documented commands with ``findmnt`` defined as given."""
    script = f"{findmnt}\ntask={task!r}\n{_snippet(document)}\n"
    return subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed argv
        [str(_BASH), "-c", script],
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": "/usr/bin:/bin", **env},
        timeout=30,
    )


def _listing(*targets: str) -> str:
    """Define ``findmnt`` to print these raw targets and succeed."""
    body = "\n".join(targets)
    return f"findmnt() {{ cat <<'EOF'\n{body}\nEOF\n}}"


@pytest.fixture
def task(tmp_path: Path) -> str:
    """Return the canonical path of an existing task directory."""
    directory = tmp_path.resolve() / "task"
    directory.mkdir()
    return str(directory)


pytestmark = pytest.mark.skipif(_BASH is None, reason="bash is required")


@pytest.mark.parametrize("document", _DOCUMENTS)
def test_only_mounts_at_or_below_the_task_are_listed(document: str, task: str) -> None:
    """A sibling sharing the prefix is left out and escapes are decoded."""
    listing = _listing(
        "/",
        task,
        rf"{task}/a\x20b",
        rf"{task}/back\x5cslash",
        f"{task}/deep/bind",
        f"{task}2",
        f"{task}2/bind",
        task[:-1],
        f"/srv/other{task}/x",
    )

    done = _run(document, task, listing)

    assert done.stdout.splitlines() == [
        f"{task}/deep/bind",
        rf"{task}/back\slash",
        f"{task}/a b",
        task,
    ], done.stdout


@pytest.mark.parametrize("document", _DOCUMENTS)
def test_a_complete_listing_with_no_match_says_so(document: str, task: str) -> None:
    """The go-ahead is a message, so silence never means safe."""
    done = _run(document, task, _listing("/", f"{task}2"))

    assert (done.stdout, done.stderr) == (f"{_CLEAR}\n", ""), done


@pytest.mark.parametrize("document", _DOCUMENTS)
@pytest.mark.parametrize(
    "findmnt",
    [
        "findmnt() { return 1; }",
        "findmnt() { echo /; return 1; }",
        "findmnt() { :; }",
    ],
    ids=["no-output", "partial-output", "empty-success"],
)
def test_an_untrustworthy_listing_gives_no_go_ahead(
    document: str, task: str, findmnt: str
) -> None:
    """A failed or empty listing is reported, never read as no mounts."""
    done = _run(document, task, findmnt)

    assert not done.stdout, done.stdout
    assert "do not remove" in done.stderr, done.stderr


@pytest.mark.parametrize("document", _DOCUMENTS)
def test_a_missing_findmnt_gives_no_go_ahead(
    document: str, task: str, tmp_path: Path
) -> None:
    """Without the command there is no listing to trust."""
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("realpath", "sort"):
        found = shutil.which(name)
        assert found, f"{name} is required"
        (tools / name).symlink_to(found)

    done = _run(document, task, "", PATH=str(tools))

    assert not done.stdout, done.stdout
    assert "do not remove" in done.stderr, done.stderr


@pytest.mark.parametrize("document", _DOCUMENTS)
def test_an_unresolved_task_gives_no_go_ahead(document: str, task: str) -> None:
    """A task path that does not resolve cannot be compared with mounts."""
    done = _run(document, f"{task}/absent", _listing("/"))

    assert not done.stdout, done.stdout
    assert "do not remove" in done.stderr, done.stderr
