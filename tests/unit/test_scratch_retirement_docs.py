r"""Run the mount filter that the retirement procedure tells operators to use.

Mounts cannot be created in the test environment, so ``findmnt`` is replaced by
a function that prints sample raw output, in which it escapes spaces and
backslashes as ``\x20`` and ``\x5c``. The test pins the filtering alone.
"""

import re
import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import] - runs the documented commands.
import textwrap
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_BASH = shutil.which("bash")
_SAMPLE = (
    "/",
    "/srv/task",
    r"/srv/task/a\x20b",
    r"/srv/task/back\x5cslash",
    "/srv/task/deep/bind",
    "/srv/task2",
    "/srv/task2/bind",
    "/srv/tas",
    "/srv/other/srv/task/x",
)
_INSIDE = [
    "/srv/task/deep/bind",
    r"/srv/task/back\slash",
    "/srv/task/a b",
    "/srv/task",
]


def _snippet(document: str) -> str:
    """Return the documented commands that list mounts inside a task."""
    text = (_ROOT / document).read_text(encoding="utf-8")
    pattern = r"^( *)findmnt -rno TARGET.*?^\1done.*?$"
    match = re.search(pattern, text, re.MULTILINE | re.DOTALL)
    assert match, f"{document} must list mounts with findmnt"
    return textwrap.dedent(match.group(0))


@pytest.mark.skipif(_BASH is None, reason="bash is required")
@pytest.mark.parametrize(
    "document", ["docs/users-guide.md", "docs/man/git-scratch.rst"]
)
def test_the_documented_filter_keeps_only_mounts_at_or_below_the_task(
    document: str,
) -> None:
    """A sibling sharing the prefix is left out and escapes are decoded."""
    sample = "\n".join(_SAMPLE)
    script = (
        f"findmnt() {{ cat <<'EOF'\n{sample}\nEOF\n}}\n"
        f"task=/srv/task\n{_snippet(document)}\n"
    )

    done = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed argv
        [str(_BASH), "-c", script], capture_output=True, text=True, check=True
    )

    assert done.stdout.splitlines() == _INSIDE, done.stdout
