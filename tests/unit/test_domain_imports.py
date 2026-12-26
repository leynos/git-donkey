"""The pure domain modules import no Git, filesystem, or observability layer.

The boundary the domain draws is what makes the forensic paths testable without
a repository: a value type or a decision module may read only the standard
library's pure modules and other pure ``git_donkey`` modules. A module that
reaches for GitPython, a filesystem, a socket, a subprocess, or the recorder has
crossed into the adapter layer and belongs in ``stack_store``,
``stack_writes``, ``stack_record_git``, ``wheresat_checkout``,
``wheresat_graph``, ``wheresat_remote_tracking``, ``wheresat_github``, or
``wheresat``. ``wheresat_report`` is presentation, deliberately outside the
pure-module list because JSON serialization and shell quoting sit at the output
edge.

The check reads each module's source with ``ast`` and considers only imports
that run at import time — a ``TYPE_CHECKING`` block may name an adapter because
it is erased before execution. The module list is explicit, so adding a new
pure module is a deliberate edit here rather than a silent exception.
``stack_record_git`` is also forbidden for pure modules: it is the Git adapter
that owns ref paths, encoding, and config-key spelling, so a domain module may
name its values only through ``stack_records`` or a port. Pure modules also
name no command-line option: a flag such as ``--parent`` belongs to the command
adapter, which maps domain errors to option wording.
"""

from __future__ import annotations

import ast
import re
import typing as typ
from pathlib import Path

import pytest

from git_donkey import stack_record_git, stack_records, wheresat_records

_PACKAGE = Path(__file__).resolve().parents[2] / "git_donkey"

_FORBIDDEN_ROOTS: typ.Final = frozenset({
    "git",
    "github3",
    "requests",
    "urllib",
    "socket",
    "subprocess",
    "shutil",
    "tempfile",
    "pathlib",
    "os",
    "git_donkey.observability",
    "git_donkey.stack_store",
    "git_donkey.stack_writes",
    "git_donkey.stack_record_git",
    "git_donkey.stack_record_evidence",
    "git_donkey.stack_record_refresh",
    "git_donkey.stack_record_publication",
    "git_donkey.stack_record_refresh_messages",
    "git_donkey.stack_record_refresh_result",
    "git_donkey.stack_record_completion",
    "git_donkey.wheresat_refresh_queries",
    "git_donkey.wheresat_refresh_messages",
    "git_donkey.wheresat_refresh_observation",
    "git_donkey.utc_clock",
    "git_donkey.utc_observations",
    "git_donkey.wheresat_remote_tracking",
    "git_donkey.wheresat_graph",
    "git_donkey.wheresat_checkout",
    "git_donkey.wheresat_github",
    "git_donkey.wheresat_writes",
    "git_donkey.wheresat_refs",
    "git_donkey.wheresat_worktrees",
    "git_donkey.wheresat_shallowness",
    "git_donkey.wheresat_merges",
    "git_donkey.wheresat_diffs",
    "git_donkey.wheresat_objects",
})

_PURE_MODULES: typ.Final = (
    "stack_records",
    "stack_record_ports",
    "scratch_recognition",
    "wheresat_records",
    "wheresat_errors",
    "wheresat_faults",
    "wheresat_landed",
    "wheresat_shared_record",
    "wheresat_gates",
    "wheresat_ordering",
    "wheresat_policy",
    "wheresat_run_policy",
    "wheresat_ladder",
    "wheresat_heads",
    "wheresat_parents",
    "wheresat_parent_claims",
    "wheresat_collect",
    "wheresat_deep",
    "wheresat_patches",
    "wheresat_facts",
    "wheresat_ancestry",
    "wheresat_request",
    "wheresat_ports",
    "wheresat_payload",
    "wheresat_boundary_retention",
    "wheresat_dependencies",
)


def _is_type_checking(test: ast.expr) -> bool:
    """Return whether an ``if`` test names ``TYPE_CHECKING``."""
    match test:
        case ast.Name(id="TYPE_CHECKING"):
            return True
        case ast.Attribute(attr="TYPE_CHECKING"):
            return True
        case _:
            return False


class _RuntimeImports(ast.NodeVisitor):
    """Collect import names outside ``TYPE_CHECKING`` blocks."""

    def __init__(self, module: str) -> None:
        """Start with no imports collected, resolving relative imports in ``module``."""
        self.module = module
        self.names: set[str] = set()

    def visit_If(self, node: ast.If) -> None:
        """Walk an ordinary ``if`` body but skip a ``TYPE_CHECKING`` block."""
        if _is_type_checking(node.test):
            for other in node.orelse:
                self.visit(other)
            return
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> None:
        """Record a plain import."""
        self.names.update(alias.name for alias in node.names)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        """Record a from-import as both module and member paths."""
        module = self._imported_module(node)
        if module is None:
            return
        if module:
            self.names.add(module)
            self.names.update(f"{module}.{alias.name}" for alias in node.names)
        else:
            self.names.update(alias.name for alias in node.names)

    def _imported_module(self, node: ast.ImportFrom) -> str | None:
        """Return the module a from-import names, or ``None`` if it is invalid."""
        if node.level:
            return self._resolve_relative(node)
        return node.module

    def _resolve_relative(self, node: ast.ImportFrom) -> str | None:
        """Resolve a relative from-import against this module's package."""
        package = self.module.split(".")[:-1]
        parents = node.level - 1
        if parents > len(package):
            return None
        if parents:
            package = package[:-parents]
        if node.module is not None:
            package = [*package, node.module]
        return ".".join(package)


def _runtime_imports_from(source: str, module: str) -> set[str]:
    """Return the runtime imports in ``source`` for the named module."""
    visitor = _RuntimeImports(module)
    visitor.visit(ast.parse(source))
    return visitor.names


def _module_name(path: Path) -> str:
    """Return the dotted module name for a file under the package."""
    parts = path.relative_to(_PACKAGE).with_suffix("").parts
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(("git_donkey", *parts))


def _runtime_imports(path: Path) -> set[str]:
    """Return the modules a source file imports at runtime."""
    return _runtime_imports_from(path.read_text(encoding="utf-8"), _module_name(path))


def _forbidden(modules: set[str]) -> list[str]:
    """Return the imported names that cross the domain boundary."""
    return sorted(
        name
        for name in modules
        if any(name == root or name.startswith(f"{root}.") for root in _FORBIDDEN_ROOTS)
    )


@pytest.mark.parametrize("module", _PURE_MODULES)
def test_a_pure_domain_module_imports_no_adapter_at_runtime(module: str) -> None:
    """A pure module's source reaches no Git, filesystem, or observability module."""
    imports = _runtime_imports(_PACKAGE / f"{module}.py")

    crossing = _forbidden(imports)

    assert not crossing, (
        f"{module} imports adapter-layer module(s) {crossing}: move the call to "
        "the orchestrator or return a value the adapter records"
    )


def test_a_relative_adapter_import_is_resolved_against_the_package() -> None:
    """A relative import cannot hide an adapter module from the guard."""
    imports = _runtime_imports_from(
        "from .stack_writes import Writer\n", "git_donkey.wheresat_gates"
    )

    assert "git_donkey.stack_writes" in _forbidden(imports), (
        f"the relative import must resolve to its package, got {imports}"
    )


def test_a_relative_import_inside_type_checking_is_ignored() -> None:
    """A type-only relative import is erased before runtime, so it is allowed."""
    source = (
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from .stack_writes import Writer\n"
    )

    assert not _forbidden(_runtime_imports_from(source, "git_donkey.wheresat_gates")), (
        "type-checking imports must not be treated as runtime dependencies"
    )


def test_the_domain_modules_hold_no_recorder_calls() -> None:
    """The recorder is reached only from the orchestrator and the write adapter."""
    for module in ("wheresat_ladder", "wheresat_collect", "wheresat_faults"):
        source = (_PACKAGE / f"{module}.py").read_text(encoding="utf-8")
        assert "get_recorder" not in source, f"{module} should not emit observations"


def test_the_git_adapter_module_holds_the_ref_vocabulary() -> None:
    """The vocabulary moved out of the domain lives in the Git adapter module."""
    for name in (
        "BASE_NAMESPACE",
        "TOMBSTONE_NAMESPACE",
        "LOCAL_BRANCH_PREFIX",
        "REMOTE_TRACKING_PREFIX",
        "BACKUP_REF_PREFIX",
        "backup_ref",
        "local_branch_ref",
        "remote_head_ref",
        "classify_parent_ref",
        "base_ref_path",
        "tombstone_ref_path",
        "encode_ref_component",
        "decode_ref_component",
        "validate_ref_component",
        "ref_component_rejection",
        "RecordKey",
        "record_values",
    ):
        assert hasattr(stack_record_git, name), f"the adapter should hold {name}"
        assert not hasattr(stack_records, name), (
            f"the domain should no longer name {name}"
        )
    assert not hasattr(wheresat_records, "backup_ref"), (
        "backup_ref belongs to the Git adapter, not the pure value vocabulary"
    )


_CLI_OPTION: typ.Final = re.compile(r"--[A-Za-z][A-Za-z0-9-]*")
"""A command-line option spelling, such as ``--record`` or ``--deep``."""


def _string_constants(source: str) -> list[str]:
    """Return every string constant in ``source``, docstrings included."""
    return [
        node.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


_DOMAIN_REASON_MODULES: typ.Final = (
    *_PURE_MODULES,
    "wheresat_parent_head",
    "wheresat_record_refresh",
    "wheresat_remotes",
    "wheresat_environment",
    "wheresat_github",
    "wheresat_github_refusals",
    "wheresat_github_search",
    "wheresat_github_transport",
    "wheresat_writes",
)
"""Modules that raise domain errors or write assessment reasons.

Beyond the pure modules, these command-side modules produce reason strings or
raise errors that can reach an assessment; none may embed operator option
wording, which belongs to the command adapter.
"""


@pytest.mark.parametrize("module", _DOMAIN_REASON_MODULES)
def test_a_domain_reason_module_names_no_command_line_option(module: str) -> None:
    """A domain module names no CLI option in code, prose, or comments."""
    source = (_PACKAGE / f"{module}.py").read_text(encoding="utf-8")
    strings = _string_constants(source)
    strings.extend(line.split("#", 1)[1] for line in source.splitlines() if "#" in line)

    found = sorted({option for text in strings for option in _CLI_OPTION.findall(text)})

    assert not found, (
        f"{module} names command-line option(s) {found}: keep option spelling in "
        "the command adapter and describe the domain choice neutrally"
    )
