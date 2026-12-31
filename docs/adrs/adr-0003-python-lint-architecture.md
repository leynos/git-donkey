# Architectural decision record (ADR) 003: Python lint architecture

## Status

Accepted. `make lint` runs complementary Python lint checks in a fixed order,
with Skylos last as the blocking production dead-code detector.

Amended by ADR-0007 (2026-12-31): see [Amendments](#amendments).

## Date

2026-08-23.

## Context and Problem Statement

`git-donkey` already combines Ruff, `interrogate`, `pyscn`, two Pylint passes,
and `ambrleaks` in one local and continuous-integration lint target. Those
tools cover fast source and style feedback, docstring completeness, static
analysis, house-style checks, and snapshot leakage. They do not provide a
strict production-only dead-code gate.

Skylos provides that final check, but its analysis is only reliable when its
own runtime Abstract Syntax Tree (AST) understands the project's syntax. It
also distinguishes typed entry points for implicit callers from documented
allow-list exceptions. The lint architecture needs a reproducible invocation
that preserves those boundaries without adopting benchmark infrastructure.

## Decision Drivers

- Keep one blocking lint target for local development and continuous
  integration.
- Detect production dead code without test-only references keeping it live.
- Prevent parser-version drift from creating phantom findings.
- Make every exception narrow, explained, and reviewable.

## Decision Outcome / Proposed Direction

`make lint` runs these Python lint checks in order:

1. Ruff for fast source and docstring-style checks.
2. `interrogate` for docstring coverage.
3. `pyscn` for static analysis.
4. The built-in Pylint pass for its curated upstream message set.
5. The df12-python-lints Pylint pass for the plugin's house-style checkers.
6. `ambrleaks` for unredacted values in syrupy snapshot files.
7. Skylos for strict production dead-code detection.

The Makefile's `SKYLOS` macro runs the installed `df12-skylos` command from
df12-python-lints, whose `skylos` extra carries the one Skylos pin, under
Python 3.14. The production roots (`git_donkey`) live in `[tool.df12_skylos]`,
the exclusion (`tests`) in `[tool.skylos]`, and the strict gate in
`[tool.skylos.gate]`. Python 3.14 is required because Skylos parses source
using that runtime's AST, preventing newer syntax from becoming a phantom
dead-code finding.

When an implicit runtime caller is verified, a typed Skylos entry-point rule is
preferred. A documented allow-list exception is permitted only where that rule
cannot model the boundary, and it must include a caller-specific reason.
`make skylos-allow` passes `SYMBOL` and `REASON` to `df12-skylos allow`, which
accepts only non-whitespace values, returning exit status 2 when either is
absent, and holds the ignored repository-local `.pyproject.toml.df12.lock`
across its read-modify-write update, so concurrent documented exceptions cannot
overwrite one another. The command and its behaviour are tested in
df12-python-lints, and CI runs the shared-actions `df12-skylos` action.

## Consequences

- `make lint` and continuous integration block unexplained production dead
  code.
- Test-only references cannot suppress a production finding.
- The df12-python-lints revision (`DF12_SKYLOS_SHA`) and the Makeutil version
  are explicit contracts that require a deliberate update.
- Concurrent documented-exception updates serialize through the local lock
  file, which is not committed.
- Contributors must investigate every finding instead of applying broad
  allow-list entries.

## Amendments

### 2026-12-31: CI route

Amended by [ADR-0007](adr-0007-gates-run-through-make-lint.md).

CI no longer calls the shared-actions `df12-skylos` action. The job already runs
`make lint`, which runs the gate, so the separate step only repeated it. This
replaces the CI route named earlier in this record; the rest stands.
