# Documentation index

This index summarizes the maintained project documentation.

- [Developer guide](developers-guide.md) records local tooling, test
  conventions, the Python lint workflow, and the release procedure.
- [Repository layout](repository-layout.md) is the canonical map of the
  repository's paths and each module's responsibilities.
- [ADR-003: Python lint architecture][adr-003] records the Skylos dead-code
  tier and its exception policy.
- [ADR-004: Release pipeline][adr-004] records the attested, reconciled
  publication of the sdist and wheel to PyPI and the GitHub Release.
- [ADR-005: Shared stack records][adr-005] records the record format and
  lifecycle the three commands share.
- [ADR-006: Squash-restack evidence precedence][adr-006] records the evidence
  tiers, the gate conjunction, and the exit codes `git wheresat` uses.
- [ADR-007: Gates run through `make lint`][adr-007] records that CI runs the
  df12 gates once.
- [Documentation style guide](documentation-style-guide.md) defines project
  documentation conventions.
- [Git FAFO adoption](git-fafo-adoption.md) explains existing-repository
  adoption.
- [Plonk cleanup policy](plonk-cleanup-policy.md) records which completed
  worktrees `git plonk` removes, which it skips or leaves unverified, and how
  completion is judged.
- [Scratch retention policy](scratch-retention-policy.md) records scratch
  ownership, expiry, authorization, and safe removal decisions.
- [Proposed RFC 0001](rfcs/rfc-0001-scratch-cleaner-for-rust-cleanup.md)
  proposes a `rust-cleanup` plugin that removes expired scratch caches; it is
  not implemented.
- [Scripting standards](scripting-standards.md) records requirements for local
  automation.
- [Squash-restack boundary recovery](squash-restack-boundary-recovery.md)
  specifies how `git wheresat` derives the exclusive replay boundary.
- [The shared stack record](stack-records.md) specifies the record format and
  lifecycle that `git donkey`, `git plonk`, and `git wheresat` share.
- [Users' guide](users-guide.md) explains the public command-line workflows.
- [Worktree-management skill](../skill/git-donkey-worktrees/SKILL.md) provides
  an agent workflow for creation, reuse, stacked branches, and reviewed cleanup
  with `git donkey` and `git plonk`.
- [Worktree layouts](worktree-layouts.md) records where `git donkey` creates
  worktrees, how a bare repository collection is supported, and the
  `donkey.worktreesRoot` override.
- [0.2.0 migration guide](v0-2-0-migration-guide.md) records the user-visible
  changes for users upgrading from 0.1.0, including the base-selection and
  cleanup changes and the new comparison commands.
- [0.3.0 migration guide](v0-3-0-migration-guide.md) records the
  new `git scratch` and `git wheresat` commands, bare repository support, stack
  records and the wider `git plonk` completion checks for users upgrading from
  0.2.0.
- [0.3.1 migration guide](v0-3-1-migration-guide.md) records the `git scratch`
  fixes for users upgrading from 0.3.0.

[adr-003]: adrs/adr-0003-python-lint-architecture.md
[adr-004]: adrs/adr-0004-release-pipeline.md
[adr-005]: adrs/adr-0005-shared-stack-records.md
[adr-006]: adrs/adr-0006-squash-restack-evidence-precedence.md
[adr-007]: adrs/adr-0007-gates-run-through-make-lint.md
